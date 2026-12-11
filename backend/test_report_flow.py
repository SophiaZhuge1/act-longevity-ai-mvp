"""HTTP workflow tests. Email/Stripe are fixtures; no real messages or charges."""
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import Request, build_opener, HTTPCookieProcessor
from urllib.error import HTTPError
from unittest.mock import patch

import app
from store import Store


class ReportFlowTests(unittest.TestCase):
    def setUp(self):
        self.client = build_opener(HTTPCookieProcessor())
        self.temp = tempfile.TemporaryDirectory()
        self.patches = [patch('store.LOCAL_DB', Path(self.temp.name) / 'db.json'),
                        patch.dict(os.environ, {'MONGODB_URI': '', 'REQUIRE_MONGODB': 'false'}),
                        patch('report_pdf.REPORT_DIR', Path(self.temp.name))]
        for p in self.patches: p.start()
        self.store = Store()
        self.patches += [patch.object(app, 'store', self.store), patch.object(app.billing, 'status', return_value={'active': False})]
        for p in self.patches[3:]: p.start()
        app.RATE_LIMITS.clear()
        self.server = app.ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join()
        for p in reversed(self.patches): p.stop()
        self.temp.cleanup()

    def post(self, path, payload):
        request = Request(f'http://127.0.0.1:{self.server.server_port}{path}', data=json.dumps(payload).encode(), headers={'Content-Type': 'application/json'})
        try: response = self.client.open(request)
        except HTTPError as error: response = error
        return response.status, json.load(response)

    def sign_in(self, password='fixture password', email='test@example.com', postcode='SW1A 1AA'):
        return self.post('/api/members/login', {'email': email, 'postcode': postcode, 'password': password})

    def assessment(self, session):
        return self.post('/api/assessments', {
            'profile': {'name': 'Synthetic <Test>', 'postcode': 'sw1a1aa', 'dob': '1950-01-01'},
            'answers': {}, 'consent': {'report': True, 'legal': True},
            'waitlist': {'email': ' TEST@example.com ', 'join': False}, 'member_access': session,
            'paid': True, 'report_tier': 'paid',
        })

    def test_returning_history_requires_credentials_and_premium(self):
        status, session = self.sign_in()
        self.assertEqual(status, 200)
        status, first = self.assessment(session)
        self.assertEqual(status, 201)
        self.assertNotIn('delivery', first)
        self.assertNotIn('history', first)
        self.assertEqual(self.sign_in(password='wrong password')[0], 400)
        status, returning = self.sign_in(email=' TEST@example.com ', postcode='sw1a1aa')
        self.assertEqual(status, 200)
        self.assertEqual(returning['report']['user_id'], first['user_id'])
        self.assertNotIn('history', returning)
        self.assertNotIn('history', self.post('/api/billing/status', first)[1])
        self.assertNotIn('history', self.post('/api/report', first)[1])
        with patch.object(app.billing, 'status', return_value={'active': True}):
            _, premium = self.post('/api/billing/status', first)
            self.assertEqual(premium['history'][0]['assessment_id'], first['user_id'])
            self.assertIn('recommendations', premium['premium'])
        self.assertEqual(self.post('/api/report/email', first)[0], 404)
        self.assertEqual(self.assessment({})[0], 409)

    def test_passwordless_browser_does_not_claim_existing_history(self):
        _, original = self.sign_in()
        _, first = self.assessment(original)
        identity = {'email': 'test@example.com', 'postcode': 'SW1A 1AA'}
        self.assertIsNone(self.post('/api/members/browser', identity)[1]['report'])
        status, fresh = self.assessment({})
        self.assertEqual(status, 201)
        self.assertNotEqual(fresh['user_id'], first['user_id'])
        resumed = self.post('/api/members/browser', identity)[1]['report']
        self.assertEqual(resumed['user_id'], fresh['user_id'])
        self.assertEqual(self.assessment({})[0], 402)
        with patch.object(app.billing, 'status', return_value={'active': True}):
            self.assertEqual(self.assessment({})[0], 201)
        self.client = build_opener(HTTPCookieProcessor())
        self.assertIsNone(self.post('/api/members/browser', identity)[1]['report'])

    def test_opening_profile_is_shared_and_excludes_inapplicable_answers(self):
        from scoring import PROFILE_TOPICS, QUESTIONS
        covered = [key for _, topics in PROFILE_TOPICS for key in topics]
        self.assertCountEqual(covered, [question["id"] for question in QUESTIONS])
        record = {
            "scores": {"wellbeing": 66},
            "answers": {"hearing_problem": "Yes", "regular_exercise": "Yes",
                        "falls_3_months": "No", "falls_get_up": "Yes", "gds_empty": "Yes"},
            "recommendations": [{"title": "Premium only"}],
        }
        report = app.free_report(record)
        summary = " ".join(section["text"] for section in report["wellness_profile"])
        self.assertIn("hearing difficulties", summary)
        self.assertIn("regular exercise", summary)
        self.assertIn("no falls", summary)
        self.assertNotIn("getting up", summary)
        self.assertNotIn("life is empty", summary)
        self.assertNotIn("recommendations", report)
