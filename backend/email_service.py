"""Transactional delivery; provider errors and credentials never reach clients."""
from __future__ import annotations

import base64
import json
import os
import smtplib
import ssl
from email.message import EmailMessage
from html import escape
from pathlib import Path
from urllib.request import Request, urlopen


def deliver(recipient: str, subject: str, text: str, html: str, attachment: Path | None = None, idempotency_key: str | None = None) -> dict:
    try:
        sender = os.getenv("EMAIL_FROM") or os.getenv("SMTP_FROM") or os.getenv("SMTP_USERNAME", "")
        key = os.getenv("RESEND_API_KEY", "")
        if key and sender:
            payload = {"from": sender, "to": [recipient], "subject": subject, "text": text, "html": html}
            if attachment:
                payload["attachments"] = [{"filename": attachment.name, "content": base64.b64encode(attachment.read_bytes()).decode()}]
            headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
            if idempotency_key:
                headers["Idempotency-Key"] = idempotency_key
            request = Request("https://api.resend.com/emails", data=json.dumps(payload).encode(), headers=headers, method="POST")
            with urlopen(request, timeout=20) as response:
                result = json.load(response)
            if not result.get("id"):
                raise ValueError("Missing provider receipt")
        else:
            host = os.getenv("SMTP_HOST", "")
            username = os.getenv("SMTP_USERNAME", "")
            password = os.getenv("SMTP_PASSWORD", "")
            if not all((host, username, password, sender)):
                return {"sent": False, "reason": "Email delivery is unavailable. Please try again later."}
            msg = EmailMessage()
            msg["Subject"], msg["From"], msg["To"] = subject, sender, recipient
            msg.set_content(text)
            msg.add_alternative(html, subtype="html")
            if attachment:
                msg.add_attachment(attachment.read_bytes(), maintype="application", subtype="pdf", filename=attachment.name)
            port = int(os.getenv("SMTP_PORT", "587"))
            client = smtplib.SMTP_SSL if port == 465 else smtplib.SMTP
            with client(host, port, timeout=20) as smtp:
                if port != 465:
                    smtp.starttls(context=ssl.create_default_context())
                smtp.login(username, password)
                smtp.send_message(msg)
        return {"sent": True, "to": recipient}
    except Exception:
        return {"sent": False, "reason": "Email delivery failed. Please try again later."}


def send_verification_email(recipient: str, code: str) -> dict:
    text = f"Your ACT email verification code is {code}. It expires in 10 minutes and can be used once. If you did not request this, ignore this email."
    return deliver(recipient, "Verify your ACT email", text, f"<p>{escape(text)}</p>")


def send_report_email(record: dict, pdf_path: Path) -> dict:
    recipient = record.get("report_email") or record.get("waitlist", {}).get("email", "")
    if not recipient:
        return {"sent": False, "reason": "No verified report email is available."}
    paid = record.get("report_tier") == "paid"
    name = record.get("profile", {}).get("name") or "there"
    description = ("Your full report includes comprehensive personalised recommendations." if paid else
                   "Your basic report includes your wellness scores and spider chart. Subscribe to ACT Wellness Membership to unlock comprehensive personalised recommendations.")
    url = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
    text = f"Hi {name},\n\nYour ACT Healthy Longevity report is attached. {description}\n\n{url}\n\nThis is wellness support, not a diagnosis."
    return deliver(recipient, "Your ACT Healthy Longevity report", text,
                   f"<p>Hi {escape(name)},</p><p>Your ACT Healthy Longevity report is attached.</p><p>{escape(description)}</p>" +
                   (f'<p><a href="{escape(url, quote=True)}">Open ACT</a></p>' if url.startswith("https://") else "") +
                   "<p>This is wellness support, not a diagnosis.</p>", pdf_path,
                   f"report-{record['user_id']}-{record.get('report_tier', 'free')}")
