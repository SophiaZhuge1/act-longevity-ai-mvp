"""HTTP workflow tests. Email/Stripe are fixtures; no real messages or charges."""
import hashlib
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from unittest.mock import patch, Mock

import app
import email_service
from store import Store


class ReportFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.patches = [patch('store.LOCAL_DB', Path(self.temp.name) / 'db.json'),
                        patch.dict(os.environ, {'MONGODB_URI': '', 'REQUIRE_MONGODB': 'false'}),
                        patch('report_pdf.REPORT_DIR', Path(self.temp.name))]
        for p in self.patches: p.start()
        self.store = Store()
        self.patches += [patch.object(app, 'store', self.store), patch.object(app.billing, 'status', return_value={'active': False}),
                         patch.object(app, 'send_verification_email', side_effect=self.verification),
                         patch.object(app, 'send_report_email', side_effect=self.report)]
        for p in self.patches[3:]: p.start()
        app.RATE_LIMITS.clear()
        self.messages = []
        self.server = app.ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join()
        for p in reversed(self.patches): p.stop()
        self.temp.cleanup()

    def verification(self, email, code):
        self.code = code
        return {'sent': True, 'to': email}

    def report(self, record, path):
        self.messages.append((record, path.read_bytes()))
        return {'sent': True, 'to': record['report_email']}

    def post(self, path, payload):
        request = Request(f'http://127.0.0.1:{self.server.server_port}{path}', data=json.dumps(payload).encode(), headers={'Content-Type': 'application/json'})
        try: response = urlopen(request)
        except HTTPError as error: response = error
        return response.status, json.load(response)

    def verify(self, email='test@example.com', postcode='SW1A 1AA'):
        identity = {'email': email, 'postcode': postcode}
        status, challenge = self.post('/api/members/request', identity)
        self.assertEqual(status, 200)
        self.assertNotIn('history', challenge)
        payload = {**identity, **challenge, 'code': self.code}
        status, session = self.post('/api/members/verify', payload)
        self.assertEqual(status, 200)
        self.assertEqual(self.post('/api/members/verify', payload)[0], 401)
        return session

    def assessment(self, session):
        return self.post('/api/assessments', {
            'profile': {'name': 'Synthetic <Test>', 'postcode': 'sw1a1aa', 'dob': '1950-01-01'},
            'answers': {}, 'consent': {'report': True, 'legal': True},
            'waitlist': {'email': ' TEST@example.com ', 'join': False}, 'member_access': session,
            'paid': True, 'report_tier': 'paid',
        })

    def test_complete_returning_free_and_paid_flow(self):
        first_session = self.verify()
        status, first = self.assessment(first_session)
        self.assertEqual(status, 201)
        self.assertTrue(first['delivery']['email']['sent'])
        self.assertEqual(first['delivery']['tier'], 'free')
        self.assertNotIn('recommendations', first)
        self.assertTrue(self.messages[-1][1].startswith(b'%PDF'))
        again = self.verify(' TEST@example.com ', 'sw1a1aa')
        self.assertEqual(len(again['history']), 1)
        self.assertEqual(again['history'][0]['assessment_id'], first['user_id'])
        with patch.object(app.billing, 'status', return_value={'active': True}):
            status, second = self.assessment(again)
            self.assertEqual(status, 201)
            self.assertEqual(len(second['history']), 2)
            self.assertEqual(self.messages[-1][0]['report_tier'], 'paid')
            self.assertTrue(self.messages[-1][0]['recommendations'])
            status, access = self.post('/api/billing/status', second)
            self.assertIn('recommendations', access['premium'])
        self.assertEqual(self.post('/api/report', {'user_id': first['user_id'], 'chat_token': 'wrong'})[0], 403)
        self.assertEqual(self.assessment({})[0], 409)
        status, retry = self.post('/api/report/email', {'user_id': first['user_id'], 'chat_token': first['chat_token']})
        self.assertTrue(retry['email']['sent'])
        self.assertEqual(list(Path(self.temp.name).glob('*.pdf')), [])

    def test_bad_expired_and_identity_swapped_challenges(self):
        identity = {'email': 'test@example.com', 'postcode': 'SW1A1AA'}
        _, challenge = self.post('/api/members/request', identity)
        code = self.code
        self.assertEqual(self.post('/api/members/verify', {**identity, **challenge, 'code': 'wrong'})[0], 401)
        self.assertEqual(self.post('/api/members/verify', {**identity, **challenge, 'code': code})[0], 401)
        _, challenge = self.post('/api/members/request', identity)
        self.assertEqual(self.post('/api/members/verify', {**identity, **challenge, 'postcode': 'E11AA', 'code': self.code})[0], 401)
        _, challenge = self.post('/api/members/request', identity)
        self.store.auth_put(challenge['challenge'], {'kind': 'challenge'}, -1)
        self.assertEqual(self.post('/api/members/verify', {**identity, **challenge, 'code': self.code})[0], 401)

    def test_delivery_failures_do_not_leak_provider_errors(self):
        with patch.object(app.billing, 'status', side_effect=app.BillingError('secret-provider-response')):
            _, report = self.assessment(self.verify())
        self.assertFalse(report['delivery']['email']['sent'])
        self.assertNotIn('secret-provider-response', json.dumps(report))


class EmailTests(unittest.TestCase):
    def test_https_delivery_encodes_attachment_and_escapes_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'report.pdf'; path.write_bytes(b'%PDF fixture')
            response = Mock(); response.__enter__ = Mock(return_value=response); response.__exit__ = Mock()
            response.read.return_value = b'{"id":"email_test"}'
            with patch.dict(os.environ, {'RESEND_API_KEY': 'fixture', 'EMAIL_FROM': 'ACT <test@example.com>'}), patch('email_service.urlopen', return_value=response) as send:
                result = email_service.send_report_email({'user_id': 'U-test', 'profile': {'name': '<script>'}, 'report_email': 'test@example.com', 'report_tier': 'free'}, path)
            self.assertTrue(result['sent'])
            request = send.call_args.args[0]
            payload = json.loads(request.data)
            self.assertIn('Subscribe', payload['text'])
            self.assertNotIn('<script>', payload['html'])
            self.assertEqual(payload['attachments'][0]['content'], 'JVBERiBmaXh0dXJl')

    def test_provider_exception_is_redacted(self):
        with patch.dict(os.environ, {'RESEND_API_KEY': 'fixture', 'EMAIL_FROM': 'test@example.com'}), patch('email_service.urlopen', side_effect=Exception('SECRET')):
            result = email_service.send_verification_email('test@example.com', '12345678')
        self.assertFalse(result['sent'])
        self.assertNotIn('SECRET', str(result))


if __name__ == '__main__': unittest.main()
