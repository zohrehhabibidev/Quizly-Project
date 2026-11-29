"""Fresh fixtures, controlled clocks and assertions shared by six batches."""

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import override_settings
from rest_framework.test import APIClient, APITestCase
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken
from rest_framework_simplejwt.token_blacklist.models import OutstandingToken
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from auth_app.utils import generate_tokens


NOW = datetime(2030, 1, 1, tzinfo=timezone.utc)
PASSWORD = 'Quiet-River!72-Silver'
MISSING = object()
TEST_SETTINGS = {
    'ROOT_URLCONF': 'auth_app.tests.urls',
    'ALLOWED_HOSTS': ['testserver'],
    'CORS_ALLOWED_ORIGINS': ['https://frontend.example'],
}


class FrozenDateTime(datetime):
    """Control PyJWT's wall clock without replacing JWT verification."""

    @classmethod
    def now(cls, tz=None):
        """Return the fixed instant in the requested timezone."""
        return NOW if tz is None else NOW.astimezone(tz)


def make_user(username='alice'):
    """Create a real user with an independently hashed password."""
    return get_user_model().objects.create_user(
        username=username, email=f'{username}@example.com', password=PASSWORD,
    )


def client_with(tokens=None):
    """Build a fresh local client with only the requested cookies."""
    client = APIClient(enforce_csrf_checks=True)
    for kind, value in (tokens or {}).items():
        client.cookies[f'{kind}_token'] = value
    return client


def post(client, endpoint, data=None, **headers):
    """Send local JSON with a same-origin header unless overridden."""
    headers.setdefault('HTTP_ORIGIN', 'http://testserver')
    return client.post(f'/api/{endpoint}/', data or {},
                       format='json', **headers)


def signed_claim(tokens, kind, claim, value):
    """Sign malformed payloads with the configured real token backend."""
    token_class = AccessToken if kind == 'access' else RefreshToken
    token = token_class(tokens[kind], verify=False)
    if value is MISSING:
        token.payload.pop(claim, None)
    else:
        token[claim] = value
    return str(token)


class AuthFixtures:
    """Initialize isolation guards before creating any database fixtures."""

    def setUp(self):
        """Start test-only settings, clocks and fresh user sessions."""
        super().setUp()
        self.assert_isolated_database()
        self.enterContext(override_settings(**TEST_SETTINGS))
        self.start_clocks()
        self.user = make_user()
        self.tokens = generate_tokens(self.user)
        self.client = client_with(self.tokens)

    def assert_isolated_database(self):
        """Refuse fixture writes against either known development database."""
        database_name = str(connection.settings_dict['NAME'])
        forbidden = {'db.sqlite3', 'db_before_custom_user.sqlite3'}
        self.assertNotIn(Path(database_name).name, forbidden)
        development_name = str(settings.BASE_DIR / 'db.sqlite3')
        self.assertNotEqual(database_name, development_name)
        if connection.vendor == 'sqlite':
            self.assertTrue('memory' in database_name
                            or 'test' in database_name)

    def start_clocks(self):
        """Freeze both signature expiry and session-expiry clocks."""
        self.enterContext(patch('jwt.api_jwt.datetime', FrozenDateTime))
        self.enterContext(patch('rest_framework_simplejwt.tokens.aware_utcnow',
                                return_value=NOW))
        self.enterContext(patch('auth_app.utils.timezone.now',
                                return_value=NOW))

    def snapshot(self):
        """Capture rows to detect unexpected writes after rejection."""
        return (
            list(get_user_model().objects.values()),
            list(OutstandingToken.objects.values()),
            list(BlacklistedToken.objects.values()),
        )

    def assert_no_cookies(self, response):
        """Require failure responses to leave authentication cookies alone."""
        self.assertNotIn('access_token', response.cookies)
        self.assertNotIn('refresh_token', response.cookies)

    def assert_cookie_policy(self, cookie, kind):
        """Check HttpOnly plus the explicitly configured cookie policy."""
        key = f'{kind.upper()}_TOKEN_LIFETIME'
        lifetime = settings.SIMPLE_JWT[key]
        self.assertTrue(cookie['httponly'])
        self.assertEqual(bool(cookie['secure']), settings.AUTH_COOKIE_SECURE)
        self.assertEqual(cookie['samesite'], settings.AUTH_COOKIE_SAMESITE)
        self.assertEqual(cookie['path'], '/')
        self.assertEqual(cookie['max-age'], int(lifetime.total_seconds()))

    def assert_rejected(self, client, endpoint, status=401):
        """Require rejection without database or cookie mutation."""
        before = self.snapshot()
        response = post(client, endpoint)
        self.assertEqual(response.status_code, status)
        self.assert_no_cookies(response)
        self.assertEqual(self.snapshot(), before)
        return response

    def assert_protected(self, tokens, status=200, user=None):
        """Exercise the real configured authentication on a test-only URL."""
        response = client_with(tokens).get('/api/protected/')
        self.assertEqual(response.status_code, status)
        if status == 200:
            expected = {'user_id': (user or self.user).pk}
            self.assertEqual(response.json(), expected)
        return response


class AuthTestCase(AuthFixtures, APITestCase):
    """Use Django-managed isolated transactions for ordinary API tests."""
