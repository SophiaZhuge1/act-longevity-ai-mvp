import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from store import MemberAccessRequired, Store


SCORES = {
    "staying_healthy": 70,
    "independence": 80,
    "wellbeing": 65,
    "social_resources": 75,
    "clinical_risk": 60,
}
AI_RESULT = {
    "persona": "A concise assessment summary.",
    "recommendations": [],
    "videos": [],
    "lowest_categories": ["clinical_risk"],
    "support_priorities": [],
    "prevention_opportunities": [],
    "clinical_risks": [],
    "selected_priorities": [{"id": "movement", "title": "Exercise and movement"}],
}
PROFILE = {"name": "Jane", "dob": "1948-05-01", "postcode": "SW1A 1AA"}
WAITLIST = {"email": "jane@example.com", "join": False}


class LongitudinalStoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.local_db = Path(self.directory.name) / "store.json"
        self.patches = [patch("store.LOCAL_DB", self.local_db), patch.dict(os.environ, {"MONGODB_URI": ""})]
        for item in self.patches:
            item.start()
        self.store = Store()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.directory.cleanup()

    def access(self, email="jane@example.com", postcode="SW1A 1AA"):
        return self.store.sign_in(email, postcode, "fixture password")

    def create(self, access, profile=PROFILE, waitlist=WAITLIST):
        return self.store.create_user_record(profile, {}, SCORES, AI_RESULT, waitlist=waitlist, member_access=access)

    def test_normalized_identity_links_history(self):
        first = self.create(self.access())
        login = self.access(" JANE@example.com ", " sw1a1aa ")
        second = self.create(login)
        self.assertEqual(first["member_id"], second["member_id"])
        self.assertEqual(len(self.store.member_history(second["member_id"])), 2)
        self.assertNotIn("member_access_code", first)
        self.assertNotIn("report_email", first)
        self.assertNotIn("email", first["waitlist"])

    def test_no_history_without_verification(self):
        self.create(self.access())
        with self.assertRaises(MemberAccessRequired):
            self.create({})

    def test_session_cannot_change_identity(self):
        access = self.access()
        with self.assertRaises(MemberAccessRequired):
            self.create(access, waitlist={"email": "other@example.com"})
        with self.assertRaises(MemberAccessRequired):
            self.create(access, profile={**PROFILE, "postcode": "E1 1AA"})

    def test_same_email_different_postcode_has_separate_history(self):
        first = self.create(self.access())
        second = self.create(self.access(postcode="E1 1AA"), profile={**PROFILE, "postcode": "E1 1AA"})
        self.assertNotEqual(first["member_id"], second["member_id"])
        self.assertEqual(len(self.store.member_history(second["member_id"])), 1)

    def test_legacy_member_migration_preserves_billing_and_history(self):
        from store import email_hash
        self.store._save_member({"member_id": "legacy", "email_hash": email_hash(WAITLIST["email"]), "latest_profile": PROFILE, "stripe_customer_id": "cus_existing", "access_code_hash": __import__("hashlib").sha256(b"ACT-ABCD-2345").hexdigest()})
        with self.assertRaises(MemberAccessRequired):
            self.access()
        access = self.store.sign_in(WAITLIST["email"], PROFILE["postcode"], "ACT-ABCD-2345")
        self.assertEqual(access["member_id"], "legacy")
        self.assertEqual(self.store.billing_customer("legacy"), "cus_existing")

    def test_sessions_expire_and_store_only_token_hashes(self):
        access = self.access()
        self.assertNotIn(access["session_token"], self.local_db.read_text())
        self.store.auth_put(access["session_token"], {"kind": "session"}, -1)
        with self.assertRaises(MemberAccessRequired):
            self.create(access)


if __name__ == "__main__":
    unittest.main()
