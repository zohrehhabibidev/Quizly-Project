"""Batch 4: real malformed signatures/claims and targeted database failures."""

from unittest.mock import patch

from django.db import DatabaseError, IntegrityError, OperationalError
from rest_framework_simplejwt.tokens import RefreshToken

from auth_app.utils import generate_tokens, parse_auth_token

from .contracts import LOGOUT_FAILURE
from .helpers import (
    AuthTestCase, MISSING, NOW, PASSWORD, client_with, post, signed_claim,
)


FUTURE_TIME = int(NOW.timestamp()) + 3600


def malformed_claims():
    """List invalid required claims and malformed optional claim values."""
    return {
        'exp': (MISSING, None, [], {}, 'bad', 1e100, float('inf')),
        'iat': (None, [], {}, 'bad', float('inf'), FUTURE_TIME),
        'nbf': (None, [], {}, 'bad', float('inf'), FUTURE_TIME),
        'jti': (MISSING, None, [], {}, 42),
        'user_id': (MISSING, None, '', True, False, 1.5, [], {}, 'abc',
                    '\u00b2', '\u0661', 0, -1, '9' * 100, '9' * 5000),
        'session_id': (MISSING, None, '', True, 42, [], {}, 'a' * 31,
                       'a' * 33, 'A' * 32, 'g' * 32, '\u00e9' * 32),
    }


class MalformedClaimTests(AuthTestCase):
    """Never mock token parsing in malformed signed-payload regressions."""

    def claim_response(self, client, endpoint):
        """Dispatch a local request without mocking token validation."""
        if endpoint is None:
            return client.get('/api/protected/')
        return post(client, endpoint)

    def assert_malformed_endpoint(self, kind, endpoint):
        """Exercise each invalid signed claim with no persistent mutation."""
        for claim, values in malformed_claims().items():
            for index, value in enumerate(values):
                with self.subTest(claim=claim, case=index):
                    raw = signed_claim(self.tokens, kind, claim, value)
                    before = self.snapshot()
                    client = client_with({kind: raw})
                    response = self.claim_response(client, endpoint)
                    self.assertEqual(response.status_code, 401)
                    self.assert_no_cookies(response)
                    self.assertEqual(self.snapshot(), before)

    def test_malformed_access_claims(self):
        """Protected requests reject every malformed signed access payload."""
        self.assert_malformed_endpoint('access', None)

    def test_malformed_refresh_claims(self):
        """Refresh rejects malformed signed refresh claims without cookies."""
        self.assert_malformed_endpoint('refresh', 'token/refresh')

    def test_malformed_access_logout(self):
        """Access-only logout cannot authorize malformed signed claims."""
        self.assert_malformed_endpoint('access', 'logout')

    def test_malformed_refresh_logout(self):
        """Refresh-only logout cannot authorize malformed signed claims."""
        self.assert_malformed_endpoint('refresh', 'logout')

    def test_malformed_cookie_fallback(self):
        """Malformed signed claims allow the other valid logout credential."""
        for kind in ('access', 'refresh'):
            with self.subTest(kind=kind):
                tokens = generate_tokens(self.user)
                tokens[kind] = signed_claim(tokens, kind, 'exp', [])
                response = post(client_with(tokens), 'logout')
                self.assertEqual(response.status_code, 200)
                self.assertEqual(len(response.cookies), 2)

    def test_bad_signature_and_wrong_type(self):
        """Copied refresh/access values cannot substitute their token type."""
        self.assert_protected({'access': self.tokens['refresh']}, 401)
        self.assert_protected({'access': 'broken.signature.token'}, 401)
        self.assert_rejected(client_with({'refresh': self.tokens['access']}),
                             'token/refresh')

    def test_tampered_signatures(self):
        """Valid JWT structure with a changed signature never authenticates."""
        for kind, endpoint in (('access', None), ('refresh', 'token/refresh')):
            with self.subTest(kind=kind):
                parts = self.tokens[kind].split('.')
                first = 'A' if parts[2][0] != 'A' else 'B'
                parts[2] = first + parts[2][1:]
                client = client_with({kind: '.'.join(parts)})
                response = self.claim_response(client, endpoint)
                self.assertEqual(response.status_code, 401)
                self.assert_no_cookies(response)


class DatabaseFailureTests(AuthTestCase):
    """Inject database exceptions at narrow ORM boundaries, outside setup."""

    def assert_logout_database_failure(self, target, error=DatabaseError):
        """Logout must emit JSON 500 and preserve the client's cookie jar."""
        before = self.snapshot()
        cookies = self.client.cookies.output()
        with patch(target, side_effect=error('test database failure')):
            response = post(self.client, 'logout')
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json(), LOGOUT_FAILURE)
        self.assert_no_cookies(response)
        self.assertEqual(self.client.cookies.output(), cookies)
        self.assertEqual(self.snapshot(), before)

    def test_logout_read_failures(self):
        """Session, blacklist and user reads must not become invalid tokens."""
        targets = ('auth_app.utils.OutstandingToken.objects.filter',
                   'auth_app.utils.BlacklistedToken.objects.filter',
                   'auth_app.utils.User.objects.filter')
        for target in targets:
            with self.subTest(target=target):
                self.assert_logout_database_failure(target)

    def test_logout_revocation_failures(self):
        """Failed revocation preserves cookies for all database error types."""
        target = 'auth_app.utils.BlacklistedToken.objects.get_or_create'
        for error in (DatabaseError, IntegrityError, OperationalError):
            with self.subTest(error=error):
                self.assert_logout_database_failure(target, error)

    def assert_server_error(self, target, endpoint, tokens=None):
        """Internal failures remain 500; their body is unspecified."""
        client = client_with(self.tokens if tokens is None else tokens)
        client.raise_request_exception = False
        before = self.snapshot()
        with patch(target, side_effect=DatabaseError('test database failure')):
            response = (client.get('/api/protected/') if endpoint is None
                        else post(client, endpoint))
        self.assertEqual(response.status_code, 500)
        self.assert_no_cookies(response)
        self.assertEqual(self.snapshot(), before)

    def test_authentication_database_failures(self):
        """Authentication session, blacklist and final user reads yield 500."""
        for target in ('auth_app.utils.OutstandingToken.objects.filter',
                       'auth_app.utils.BlacklistedToken.objects.filter',
                       'auth_app.utils.User.objects.get'):
            with self.subTest(target=target):
                self.assert_server_error(target, None)

    def test_refresh_database_failures(self):
        """Refresh blacklist, user and session read failures yield 500."""
        for target in ('auth_app.utils.OutstandingToken.objects.filter',
                       'auth_app.utils.BlacklistedToken.objects.filter',
                       'auth_app.utils.User.objects.filter'):
            with self.subTest(target=target):
                self.assert_server_error(target, 'token/refresh')

    def test_token_parser_preserves_database_errors(self):
        """The normalization wrapper never translates database exceptions."""
        target = 'auth_app.utils.BlacklistedToken.objects.filter'
        error = OperationalError('test database failure')
        with patch(target, side_effect=error):
            with self.assertRaises(OperationalError):
                parse_auth_token(RefreshToken, self.tokens['refresh'])

    def test_login_database_creation_failure(self):
        """A failed outstanding-token insert creates no session or cookies."""
        self.assert_failed_login(
            'auth_app.utils.OutstandingToken.objects.create')

    def test_login_session_update_lookup_rolls_back(self):
        """Failure locating the inserted session rolls back its creation."""
        self.assert_failed_login(
            'auth_app.utils.OutstandingToken.objects.filter')

    def assert_failed_login(self, target):
        """Check login failures without weakening normal token generation."""
        before = self.snapshot()
        client = client_with()
        client.raise_request_exception = False
        credentials = {'username': self.user.username, 'password': PASSWORD}
        with patch(target, side_effect=DatabaseError('test database failure')):
            response = post(client, 'login', credentials)
        self.assertEqual(response.status_code, 500)
        self.assert_no_cookies(response)
        self.assertEqual(self.snapshot(), before)

    def test_registration_database_failure(self):
        """Registration storage errors remain server errors without cookies."""
        before = self.snapshot()
        client = client_with()
        client.raise_request_exception = False
        data = {'username': 'new', 'email': 'new@example.com',
                'password': PASSWORD, 'confirmed_password': PASSWORD}
        target = 'auth_app.serializers.User.objects.create_user'
        with patch(target, side_effect=DatabaseError('test database failure')):
            response = post(client, 'register', data)
        self.assertEqual(response.status_code, 500)
        self.assert_no_cookies(response)
        self.assertEqual(self.snapshot(), before)
