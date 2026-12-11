from __future__ import annotations

import json
import os
import hashlib
import secrets
import uuid
import time
import re
from pathlib import Path
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from threading import Lock, RLock

from scoring import PUBLIC_SCORE_LABELS, embedding, wellness_summary


DATA_DIR = Path(__file__).resolve().parent / "data"
DATA_DIR.mkdir(exist_ok=True)
LOCAL_DB = DATA_DIR / "local_store.json"
SCORE_KEYS = list(PUBLIC_SCORE_LABELS)


class MemberAccessRequired(Exception):
    pass


class Store:
    def __init__(self) -> None:
        self.mongo = None
        self.db = None
        self._local_billing_lock = Lock()
        self.auth_lock = RLock()
        uri = os.getenv("MONGODB_URI", "").strip()
        require_mongodb = os.getenv("REQUIRE_MONGODB", "false").lower() == "true"
        if uri:
            client = None
            try:
                from pymongo import MongoClient

                client = MongoClient(uri, serverSelectionTimeoutMS=5000)
                client.admin.command("ping")
                database = client[os.getenv("MONGODB_DB", "longevity_app")]
                # Retain legacy member IDs and billing references. Identity is now composite.
                indexes = database.members.index_information()
                if indexes.get("email_hash_1", {}).get("unique"):
                    database.members.drop_index("email_hash_1")
                database.members.create_index("identity_hash", unique=True, sparse=True)
                database.auth.create_index("expires_at", expireAfterSeconds=0)
                database.users.create_index([("member_id", 1), ("created_at", 1)])
            except Exception as exc:
                if client is not None:
                    client.close()
                if require_mongodb:
                    raise RuntimeError(f"MongoDB setup failed ({type(exc).__name__}). Check the connection and database permissions.") from None
                print(f"MongoDB setup failed ({type(exc).__name__}). Using local JSON storage.")
            else:
                self.mongo = client
                self.db = database
        elif require_mongodb:
            raise RuntimeError("MONGODB_URI must be configured when REQUIRE_MONGODB=true.")
        if self.db is None and not LOCAL_DB.exists():
            LOCAL_DB.write_text(json.dumps({"users": [], "vectors": [], "chat": [], "waitlist": [], "analytics": [], "members": []}, indent=2), encoding="utf-8")

    def storage_backend(self) -> str:
        return "mongodb" if self.db is not None else "local"

    def storage_ready(self) -> bool:
        if self.mongo is None:
            return True
        from pymongo import timeout
        from pymongo.errors import PyMongoError

        try:
            with timeout(2):
                self.mongo.admin.command("ping")
        except PyMongoError:
            return False
        return True

    def create_user_record(self, profile: dict, answers: dict, scores: dict, ai_result: dict, consent: dict | None = None, waitlist: dict | None = None, member_access: dict | None = None) -> dict:
        user_id = f"U-{uuid.uuid4().hex[:8]}"
        chat_token = secrets.token_urlsafe(32)
        profile = {**profile, "user_id": user_id}
        consent = consent or {}
        waitlist = waitlist or {}
        member_access = member_access or {}
        now = datetime.now(timezone.utc).isoformat()
        email = normalise_email(waitlist.get("email", ""))
        if not email or "@" not in email:
            raise MemberAccessRequired("A valid email address is required to create a private progress record.")
        identity = identity_hash(email, profile.get("postcode", ""))
        session = self.auth_get(member_access.get("session_token", ""), "session")
        if not session or session["identity_hash"] != identity:
            raise MemberAccessRequired("Start this assessment again from the welcome screen.")
        member_id = session["member_id"]
        vector_text = " ".join([
            ai_result["persona"],
            json.dumps(scores, sort_keys=True),
            " ".join(f"{k}:{v}" for k, v in answers.items()),
            " ".join(item["body"] for item in ai_result["recommendations"]),
        ])
        record = {
            "user_id": user_id,
            "member_id": member_id,
            "profile": profile,
            "answers": answers,
            "scores": scores,
            "persona": ai_result["persona"],
            "recommendations": ai_result["recommendations"],
            "videos": ai_result["videos"],
            "lowest_categories": ai_result["lowest_categories"],
            "support_priorities": ai_result["support_priorities"],
            "prevention_opportunities": ai_result["prevention_opportunities"],
            "clinical_risks": ai_result["clinical_risks"],
            "identified_concerns": ai_result.get("identified_concerns", []),
            "selected_priorities": ai_result.get("selected_priorities", []),
            "consent": {**consent, "captured_at": now},
            "waitlist": {**waitlist, "captured_at": now} if waitlist.get("join") else {"join": False},
            "created_at": now,
            "chat_token_hash": hashlib.sha256(chat_token.encode("utf-8")).hexdigest(),
        }
        vector_record = {
            "vector_id": f"persona-{user_id}",
            "user_id": user_id,
            "doc_type": "persona_health_features",
            "text": vector_text,
            "embedding": embedding(vector_text),
            "metadata": {
                "member_id": member_id,
                "postcode": profile.get("postcode") or answers.get("postcode"),
                "lowest_categories": ai_result["lowest_categories"],
                "scores": scores,
                "selected_priority_ids": [item.get("id") for item in ai_result.get("selected_priorities", [])],
                "significant_clinical_risks": [item.get("title") for item in ai_result.get("clinical_risks", []) if item.get("significant")],
            },
        }
        analytics_record = None
        if consent.get("analytics") is True:
            analytics_record = anonymised_analytics_record(user_id, profile, answers, scores, ai_result, now)
        if self.db is not None:
            self.db.users.replace_one({"user_id": user_id}, record, upsert=True)
            self.db.vector_documents.replace_one({"vector_id": vector_record["vector_id"]}, vector_record, upsert=True)
            if analytics_record is not None:
                self.db.population_analytics.replace_one({"analytics_id": analytics_record["analytics_id"]}, analytics_record, upsert=True)
            if waitlist.get("join") is True:
                self.db.waitlist.replace_one({"user_id": user_id}, waitlist_record(user_id, profile, waitlist, now), upsert=True)
        else:
            data = self._read_local()
            data.setdefault("users", [])
            data.setdefault("vectors", [])
            data.setdefault("chat", [])
            data.setdefault("waitlist", [])
            data.setdefault("analytics", [])
            data.setdefault("members", [])
            data["users"] = [x for x in data["users"] if x["user_id"] != user_id] + [record]
            data["vectors"] = [x for x in data["vectors"] if x["vector_id"] != vector_record["vector_id"]] + [vector_record]
            if analytics_record is not None:
                data["analytics"] = [x for x in data["analytics"] if x["analytics_id"] != analytics_record["analytics_id"]] + [analytics_record]
            if waitlist.get("join") is True:
                data["waitlist"] = [x for x in data["waitlist"] if x["user_id"] != user_id] + [waitlist_record(user_id, profile, waitlist, now)]
            self._write_local(data)
        self._update_member_profile(member_id, profile)
        result = {**record, "chat_token": chat_token}
        return result

    def auth_put(self, token: str, value: dict, ttl: int) -> None:
        doc = {**value, "_id": hashlib.sha256(token.encode()).hexdigest(),
               "expires_at": datetime.now(timezone.utc) + timedelta(seconds=ttl)}
        if self.db is not None:
            self.db.auth.replace_one({"_id": doc["_id"]}, doc, upsert=True)
        else:
            with self.auth_lock:
                data = self._read_local()
                doc["expires_at"] = doc["expires_at"].timestamp()
                data.setdefault("auth", {})[doc["_id"]] = doc
                self._write_local(data)

    def auth_get(self, token: str, kind: str, consume=False) -> dict | None:
        if not isinstance(token, str) or not token or len(token) > 128:
            return None
        key = hashlib.sha256(token.encode()).hexdigest()
        if self.db is not None:
            query = {"_id": key, "kind": kind, "expires_at": {"$gt": datetime.now(timezone.utc)}}
            return self.db.auth.find_one_and_delete(query) if consume else self.db.auth.find_one(query)
        with self.auth_lock:
            data = self._read_local()
            doc = data.get("auth", {}).get(key)
            if not doc or doc["kind"] != kind or doc["expires_at"] <= time.time():
                return None
            if consume:
                del data["auth"][key]
                self._write_local(data)
            return doc

    def start_browser_account(self, email: str, postcode: str, token: str) -> tuple[dict, str]:
        identity = identity_hash(email, postcode)
        session = self.auth_get(token, "session")
        if session and session["identity_hash"] == identity:
            return session, token

        # A matching identifier on its own never grants access to a previous account.
        member_id = f"M-{uuid.uuid4().hex[:12]}"
        member = {"member_id": member_id, "email_hash": email_hash(email),
                  "identity_hash": f"{identity}:{member_id}",
                  "created_at": datetime.now(timezone.utc).isoformat(), "latest_profile": {}}
        if self.db is not None:
            self.db.members.insert_one(member)
        else:
            self._save_member(member)
        token = secrets.token_urlsafe(32)
        session = {"kind": "session", "identity_hash": identity, "member_id": member_id}
        self.auth_put(token, session, 30 * 24 * 3600)
        return session, token

    def sign_in(self, email: str, postcode: str, password: str) -> dict:
        identity = identity_hash(email, postcode)
        if not isinstance(password, str) or not 12 <= len(password) <= 128:
            raise ValueError("Enter a password of 12 to 128 characters.")
        with self.auth_lock:
            member = self._member_by_identity(email, postcode, migrate=False)
            if member:
                saved = member.get("password_hash")
                if saved:
                    salt, digest = saved.split(":")
                    valid = secrets.compare_digest(password_digest(password, salt), digest)
                else:
                    legacy = hashlib.sha256(password.strip().upper().encode()).hexdigest()
                    valid = secrets.compare_digest(member.get("access_code_hash", ""), legacy)
                if not valid:
                    raise MemberAccessRequired("Those sign-in details did not match.")
            else:
                salt = secrets.token_hex(16)
                member = {"member_id": f"M-{uuid.uuid4().hex[:12]}",
                          "identity_hash": identity, "email_hash": email_hash(email),
                          "password_hash": f"{salt}:{password_digest(password, salt)}",
                          "created_at": datetime.now(timezone.utc).isoformat(), "latest_profile": {}}
                if self.db is not None:
                    result = self.db.members.update_one({"identity_hash": identity}, {"$setOnInsert": member}, upsert=True)
                    if result.upserted_id is None:
                        raise MemberAccessRequired("Please try signing in again.")
                else:
                    self._save_member(member)
            if "identity_hash" not in member:
                member = self._member_by_identity(email, postcode)
            token = secrets.token_urlsafe(32)
            self.auth_put(token, {"kind": "session", "identity_hash": identity, "member_id": member["member_id"]}, 7200)
            return {"session_token": token, "member_id": member["member_id"],
                    "latest_profile": member.get("latest_profile", {})}

    def _member_by_identity(self, email: str, postcode: str, migrate=True) -> dict | None:
        identity = identity_hash(email, postcode)
        if self.db is not None:
            member = self.db.members.find_one({"identity_hash": identity}, {"_id": 0})
            candidates = list(self.db.members.find({"email_hash": email_hash(email), "identity_hash": {"$exists": False}}, {"_id": 0}))
        else:
            members = self._read_local().get("members", [])
            member = next((m for m in members if m.get("identity_hash") == identity), None)
            candidates = [m for m in members if m.get("email_hash") == email_hash(email) and not m.get("identity_hash")]
        if member:
            return member
        # Only migrate an exact legacy match after credential verification.
        matches = [m for m in candidates if normalise_postcode(m.get("latest_profile", {}).get("postcode", "")) == normalise_postcode(postcode)]
        if len(matches) == 1:
            member = matches[0]
            if migrate:
                member = {**member, "identity_hash": identity}
                self._save_member(member)
            return member
        return None

    def member_report(self, member_id: str, user_id: str) -> dict | None:
        record = self.get_user(user_id)
        if not record or record.get("member_id") != member_id:
            return None
        token = secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode()).hexdigest()
        if self.db is not None:
            self.db.users.update_one({"user_id": user_id, "member_id": member_id}, {
                "$push": {"return_token_hashes": {"$each": [digest], "$slice": -10}},
            })
        else:
            data = self._read_local()
            stored = next(item for item in data["users"] if item["user_id"] == user_id)
            stored["return_token_hashes"] = (stored.get("return_token_hashes", []) + [digest])[-10:]
            self._write_local(data)
        return {**record, "chat_token": token}

    def authorised_report(self, user_id: str, token: str) -> dict | None:
        if not isinstance(user_id, str) or not isinstance(token, str) or not token or len(token) > 128:
            return None
        record = self.get_user(user_id)
        if not record:
            return None
        digest = hashlib.sha256(token.encode()).hexdigest()
        hashes = [record.get("chat_token_hash", ""), *record.get("return_token_hashes", [])]
        return record if any(secrets.compare_digest(digest, value) for value in hashes) else None

    def billing_customer(self, member_id: str) -> str | None:
        if self.db is not None:
            member = self.db.members.find_one({"member_id": member_id}, {"stripe_customer_id": 1})
        else:
            member = next((item for item in self._read_local()["members"] if item["member_id"] == member_id), None)
        return member.get("stripe_customer_id") if member else None

    def set_billing_customer(self, member_id: str, customer: str) -> None:
        if self.db is not None:
            self.db.members.update_one({"member_id": member_id}, {"$set": {"stripe_customer_id": customer}})
            return
        data = self._read_local()
        member = next(item for item in data["members"] if item["member_id"] == member_id)
        member["stripe_customer_id"] = customer
        self._write_local(data)

    @contextmanager
    def billing_lock(self, member_id: str):
        if self.db is None:
            with self._local_billing_lock:
                yield True
            return
        owner = secrets.token_hex(16)
        now = datetime.now(timezone.utc)
        acquired = self.db.members.update_one({
            "member_id": member_id,
            "$or": [{"billing_lock": {"$exists": False}}, {"billing_lock.until": {"$lt": now}}],
        }, {"$set": {"billing_lock": {"until": now + timedelta(seconds=90), "owner": owner}}})
        try:
            yield bool(acquired.modified_count)
        finally:
            if acquired.modified_count:
                self.db.members.update_one(
                    {"member_id": member_id, "billing_lock.owner": owner},
                    {"$unset": {"billing_lock": ""}},
                )

    def member_history(self, member_id: str) -> list[dict]:
        if self.db is not None:
            records = list(self.db.users.find({"member_id": member_id}, {"_id": 0}).sort("created_at", 1))
        else:
            records = sorted((item for item in self._read_local().get("users", []) if item.get("member_id") == member_id), key=lambda item: item.get("created_at", ""))
        return [history_item(record) for record in records]

    def _save_member(self, member: dict) -> None:
        if self.db is not None:
            self.db.members.replace_one({"member_id": member["member_id"]}, member, upsert=True)
            return
        data = self._read_local()
        data.setdefault("members", [])
        data["members"] = [item for item in data["members"] if item.get("member_id") != member["member_id"]] + [member]
        self._write_local(data)

    def _update_member_profile(self, member_id: str, profile: dict) -> None:
        if self.db is not None:
            self.db.members.update_one({"member_id": member_id}, {"$set": {"latest_profile": profile}})
            return
        data = self._read_local()
        for member in data.get("members", []):
            if member.get("member_id") == member_id:
                member["latest_profile"] = profile
                break
        self._write_local(data)

    def list_users(self) -> list[dict]:
        if self.db is not None:
            return list(self.db.users.find({}, {"_id": 0}))
        return self._read_local()["users"]

    def get_user(self, user_id: str) -> dict | None:
        if self.db is not None:
            return self.db.users.find_one({"user_id": user_id}, {"_id": 0})
        return next((x for x in self._read_local()["users"] if x["user_id"] == user_id), None)

    def update_user_delivery(self, user_id: str, delivery: dict) -> None:
        if self.db is not None:
            self.db.users.update_one({"user_id": user_id}, {"$set": {"delivery": delivery}})
            return
        data = self._read_local()
        for user in data.get("users", []):
            if user.get("user_id") == user_id:
                user["delivery"] = delivery
                break
        self._write_local(data)

    def vector_search(self, query: str, limit: int = 3) -> list[dict]:
        query_vec = embedding(query)
        vectors = list(self.db.vector_documents.find({}, {"_id": 0})) if self.db is not None else self._read_local()["vectors"]
        ranked = sorted(vectors, key=lambda v: cosine(query_vec, v["embedding"]), reverse=True)
        return ranked[:limit]

    def save_chat(self, user_id: str, message: str, answer: str) -> None:
        chat = {"user_id": user_id, "message": message, "answer": answer}
        if self.db is not None:
            self.db.chat.insert_one(chat)
        else:
            data = self._read_local()
            data["chat"].append(chat)
            self._write_local(data)

    def recent_chat(self, user_id: str, limit: int = 6) -> list[dict]:
        if self.db is not None:
            return list(reversed(list(self.db.chat.find({"user_id": user_id}, {"_id": 0}).sort("_id", -1).limit(limit))))
        return [turn for turn in self._read_local().get("chat", []) if turn.get("user_id") == user_id][-limit:]

    def _read_local(self) -> dict:
        return json.loads(LOCAL_DB.read_text(encoding="utf-8"))

    def _write_local(self, data: dict) -> None:
        LOCAL_DB.write_text(json.dumps(data, indent=2), encoding="utf-8")


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def normalise_email(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Enter a valid email address.")
    return value.strip().lower()


def email_hash(email: str) -> str:
    return hashlib.sha256(normalise_email(email).encode("utf-8")).hexdigest()


def history_item(record: dict) -> dict:
    return {
        "assessment_id": record.get("user_id"),
        "created_at": record.get("created_at"),
        "scores": {key: record.get("scores", {}).get(key, 0) for key in SCORE_KEYS},
        "summary": wellness_summary(record.get("scores", {})),
        "selected_priorities": record.get("selected_priorities", []),
        "clinical_risks": record.get("clinical_risks", []),
    }


def age_band_from_dob(dob: str) -> str:
    try:
        year = int(dob.split("-")[0])
    except Exception:
        return "unknown"
    age = datetime.now().year - year
    if age < 70:
        return "under_70"
    if age < 80:
        return "70_79"
    if age < 90:
        return "80_89"
    return "90_plus"


def anonymised_analytics_record(user_id: str, profile: dict, answers: dict, scores: dict, ai_result: dict, created_at: str) -> dict:
    postcode = profile.get("postcode") or answers.get("postcode") or ""
    source = f"{user_id}:{postcode}"
    postcode_parts = postcode.split(maxsplit=1)
    outcode = postcode_parts[0].upper() if postcode_parts else ""
    return {
        "analytics_id": f"A-{uuid.uuid5(uuid.NAMESPACE_URL, source).hex[:12]}",
        "age_band": age_band_from_dob(profile.get("dob") or answers.get("dob", "")),
        "gender": profile.get("gender") or answers.get("gender", "Prefer not to say"),
        "outcode": outcode,
        "living_arrangement": profile.get("living_arrangement") or answers.get("living_arrangement"),
        "scores": {key: scores[key] for key in SCORE_KEYS},
        "lowest_categories": ai_result.get("lowest_categories", []),
        "priority_count": len(ai_result.get("support_priorities", [])),
        "selected_priority_ids": [item.get("id") for item in ai_result.get("selected_priorities", [])],
        "clinical_risk_count": len(ai_result.get("clinical_risks", [])),
        "significant_clinical_risk_count": sum(item.get("significant") is True for item in ai_result.get("clinical_risks", [])),
        "created_at": created_at,
    }


def waitlist_record(user_id: str, profile: dict, waitlist: dict, created_at: str) -> dict:
    return {
        "user_id": user_id,
        "name": profile.get("name", ""),
        "email": waitlist.get("email", ""),
        "organisation": waitlist.get("organisation", ""),
        "interest_type": waitlist.get("interest_type", "Individual"),
        "created_at": created_at,
    }


def normalise_postcode(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Enter a valid postcode.")
    return "".join(value.split()).upper()


def identity_hash(email: str, postcode: str) -> str:
    email = normalise_email(email)
    postcode = normalise_postcode(postcode)
    if len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email) or not re.fullmatch(r"[A-Z0-9]{3,10}", postcode):
        raise ValueError("Enter a valid email address and postcode.")
    return hashlib.sha256(json.dumps([email, postcode], separators=(",", ":")).encode()).hexdigest()


def password_digest(password: str, salt: str) -> str:
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
