"""Batch 5: project-policy origin checks and credentialed CORS headers."""

from unittest.mock import patch

from django.db import DatabaseError

from auth_app.tests.contracts import ORIGIN_FAILURE
from auth_app.tests.helpers import AuthTestCase, client_with, post


class AuthMiddlewareTests(AuthTestCase):
    """Use the complete real middleware stack and fresh local clients."""

    def preflight(self, origin):
        """Request credentialed JSON POST support without authentication."""
        return client_with().options(
            '/api/logout/', HTTP_ORIGIN=origin,
            HTTP_ACCESS_CONTROL_REQUEST_METHOD='POST',
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS='content-type',
        )

    def assert_cors_allowed(self, response):
        """Require explicit origin echo and credential support."""
        self.assertEqual(response['Access-Control-Allow-Origin'],
                         'https://frontend.example')
        self.assertEqual(response['Access-Control-Allow-Credentials'], 'true')
        self.assertIn('origin', response.get('Vary', '').lower())

    def test_allowed_preflight(self):
        """An allowed preflight is unauthenticated and performs no writes."""
        before = self.snapshot()
        response = self.preflight('https://frontend.example')
        self.assertEqual(response.status_code, 200)
        self.assert_cors_allowed(response)
        self.assertIn('POST', response['Access-Control-Allow-Methods'])
        self.assertIn('content-type', response['Access-Control-Allow-Headers'])
        self.assertEqual(self.snapshot(), before)
        self.assert_no_cookies(response)

    def test_disallowed_preflight(self):
        """Disallowed preflight receives no browser CORS authorization."""
        before = self.snapshot()
        response = self.preflight('https://evil.example')
        self.assertNotIn('Access-Control-Allow-Origin', response)
        self.assertNotIn('Access-Control-Allow-Credentials', response)
        self.assertEqual(self.snapshot(), before)
        self.assert_no_cookies(response)

    def test_credentialed_success_response(self):
        """Allowed refresh includes credentials and cookie headers."""
        response = post(self.client, 'token/refresh',
                        HTTP_ORIGIN='https://frontend.example')
        self.assertEqual(response.status_code, 200)
        self.assert_cors_allowed(response)
        self.assertIn('access_token', response.cookies)

    def test_credentialed_auth_error(self):
        """Allowed cross-origin callers can read an unauthorized response."""
        response = post(client_with(), 'logout',
                        HTTP_ORIGIN='https://frontend.example')
        self.assertEqual(response.status_code, 401)
        self.assert_cors_allowed(response)

    def test_credentialed_server_error(self):
        """Handled logout errors preserve allowed-origin CORS headers."""
        target = 'auth_app.utils.BlacklistedToken.objects.get_or_create'
        with patch(target, side_effect=DatabaseError('test failure')):
            response = post(self.client, 'logout',
                            HTTP_ORIGIN='https://frontend.example')
        self.assertEqual(response.status_code, 500)
        self.assert_cors_allowed(response)
        self.assert_no_cookies(response)

    def test_trusted_origin(self):
        """Same-origin and allowlisted origins pass unsafe checks."""
        for origin in ('http://testserver', 'https://frontend.example'):
            with self.subTest(origin=origin):
                response = post(client_with(), 'probe', HTTP_ORIGIN=origin)
                self.assertEqual(response.status_code, 200)

    def assert_origin_rejected(self, headers):
        """Reject origin violations before auth can mutate cookies or rows."""
        before = self.snapshot()
        response = self.client.post('/api/logout/', {},
                                    format='json', **headers)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), ORIGIN_FAILURE)
        self.assertEqual(self.snapshot(), before)
        self.assert_no_cookies(response)

    def test_invalid_origins(self):
        """Reject missing, null, malformed, deceptive and untrusted origins."""
        origins = ('', 'null', 'https://evil.example', 'https://[broken',
                   'https://frontend.example.evil',
                   'https://frontend.example/',
                   'http://frontend.example', 'https://frontend.example:444')
        for origin in origins:
            with self.subTest(origin=origin):
                self.assert_origin_rejected({'HTTP_ORIGIN': origin})
        self.assert_origin_rejected({})

    def test_valid_referer_fallback(self):
        """Absent Origin permits trusted HTTP(S) Referer origin extraction."""
        for referer in ('http://testserver/path?q=1',
                        'https://frontend.example/page'):
            with self.subTest(referer=referer):
                response = client_with().post('/api/probe/', {}, format='json',
                                              HTTP_REFERER=referer)
                self.assertEqual(response.status_code, 200)

    def test_invalid_referers(self):
        """Reject absent scheme, malformed URL and non-HTTP referers."""
        for referer in ('', '/relative', 'https://[broken',
                        'ftp://frontend.example', 'https://evil.example/path',
                        'https://frontend.example@evil.example/path'):
            with self.subTest(referer=referer):
                self.assert_origin_rejected({'HTTP_REFERER': referer})

    def test_origin_takes_precedence(self):
        """A trusted Referer cannot override an explicitly untrusted Origin."""
        self.assert_origin_rejected({'HTTP_ORIGIN': 'https://evil.example',
                                     'HTTP_REFERER': 'http://testserver/page'})
        response = post(client_with(), 'probe',
                        HTTP_ORIGIN='http://testserver',
                        HTTP_REFERER='https://evil.example')
        self.assertEqual(response.status_code, 200)

    def test_safe_methods_bypass_origin_check(self):
        """Safe methods reach the downstream view despite hostile Origin."""
        for method in ('get', 'head', 'options', 'trace'):
            with self.subTest(method=method):
                response = getattr(client_with(), method)(
                    '/api/probe/', HTTP_ORIGIN='https://evil.example')
                self.assertEqual(response.status_code, 200)

    def test_non_api_bypasses_origin_check(self):
        """Unsafe non-API requests bypass this API-specific middleware."""
        response = client_with().post('/outside/', HTTP_ORIGIN='null')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('Access-Control-Allow-Origin', response)

    def test_all_unsafe_methods_checked(self):
        """Origin protection includes POST, PUT, PATCH and DELETE."""
        for method in ('post', 'put', 'patch', 'delete'):
            with self.subTest(method=method):
                response = getattr(client_with(), method)('/api/probe/')
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.json(), ORIGIN_FAILURE)
