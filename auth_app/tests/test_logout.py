"""Batch 3: official logout success and explicit session-policy regressions."""

from django.conf import settings
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken

from auth_app.utils import generate_tokens

from .contracts import LOGOUT_SUCCESS, LOGOUT_UNAUTHORIZED
from .helpers import (
    AuthTestCase, NOW, client_with, make_user, post, signed_claim,
)


class LogoutTests(AuthTestCase):
    """Assert revocation independently of deleting the browser cookies."""

    def assert_deleted_cookies(self, response):
        """Both deletion cookies retain the configured scope and expiry."""
        self.assertEqual(set(response.cookies),
                         {'access_token', 'refresh_token'})
        for cookie in response.cookies.values():
            self.assertEqual(cookie.value, '')
            self.assertEqual(cookie['max-age'], 0)
            self.assertEqual(cookie['expires'],
                             'Thu, 01 Jan 1970 00:00:00 GMT')
            self.assertEqual(cookie['path'], '/')
            self.assertEqual(cookie['samesite'], settings.AUTH_COOKIE_SAMESITE)

    def assert_logout_success(self, tokens):
        """Check official body, deletion attributes and persisted blacklist."""
        response = post(client_with(tokens), 'logout')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), LOGOUT_SUCCESS)
        self.assert_deleted_cookies(response)
        self.assertEqual(BlacklistedToken.objects.count(), 1)
        revoked = BlacklistedToken.objects.get().token
        self.assertEqual(revoked.token, self.tokens['refresh'])

    def test_matching_cookie_logout(self):
        """Matching access and refresh revoke the single shared session."""
        self.assert_logout_success(self.tokens)

    def test_access_only_logout(self):
        """Project policy permits logout using a valid access cookie alone."""
        self.assert_logout_success({'access': self.tokens['access']})

    def test_refresh_only_logout(self):
        """Project policy permits logout using a valid refresh cookie alone."""
        self.assert_logout_success({'refresh': self.tokens['refresh']})

    def test_invalid_access_with_valid_refresh(self):
        """An invalid access cookie does not prevent valid refresh logout."""
        self.assert_logout_success(dict(self.tokens, access='invalid'))

    def test_invalid_refresh_with_valid_access(self):
        """An invalid refresh cookie does not prevent valid access logout."""
        self.assert_logout_success(dict(self.tokens, refresh='invalid'))

    def test_expired_access_with_valid_refresh(self):
        """An expired access cookie allows valid refresh fallback."""
        expired = signed_claim(self.tokens, 'access', 'exp',
                               int(NOW.timestamp()))
        self.assert_logout_success(dict(self.tokens, access=expired))

    def test_expired_refresh_with_valid_access(self):
        """An expired refresh cookie allows valid access fallback."""
        expired = signed_claim(self.tokens, 'refresh', 'exp',
                               int(NOW.timestamp()))
        self.assert_logout_success(dict(self.tokens, refresh=expired))

    def test_missing_and_invalid_cookies(self):
        """Unauthenticated logout preserves cookies and persisted state."""
        for tokens in ({}, {'access': ''}, {'refresh': ''},
                       {'access': 'bad', 'refresh': 'bad'}):
            with self.subTest(tokens=tokens):
                response = self.assert_rejected(client_with(tokens), 'logout')
                self.assertEqual(response.json(), LOGOUT_UNAUTHORIZED)

    def test_repeated_logout(self):
        """Replaying copied cookies after logout returns policy 401."""
        self.assert_logout_success(self.tokens)
        response = self.assert_rejected(client_with(self.tokens), 'logout')
        self.assertEqual(response.json(), LOGOUT_UNAUTHORIZED)
        self.assertEqual(BlacklistedToken.objects.count(), 1)

    def test_mismatched_same_user_sessions(self):
        """Two independently valid sessions cannot be combined for logout."""
        other = generate_tokens(self.user)
        mixed = {'access': self.tokens['access'], 'refresh': other['refresh']}
        response = self.assert_rejected(client_with(mixed), 'logout')
        self.assertEqual(response.json(), LOGOUT_UNAUTHORIZED)
        self.assert_protected(self.tokens)
        self.assert_protected(other)

    def test_mismatched_different_users(self):
        """Logout rejects a valid refresh cookie owned by another user."""
        other_user = make_user('bob')
        other = generate_tokens(other_user)
        mixed = {'access': self.tokens['access'], 'refresh': other['refresh']}
        self.assert_rejected(client_with(mixed), 'logout')
        self.assert_protected(self.tokens)
        self.assert_protected(other, user=other_user)

    def test_revoked_access_and_refresh_rejected_immediately(self):
        """Saved tokens fail without waiting for JWT expiration."""
        self.assert_logout_success(self.tokens)
        self.assert_protected(self.tokens, 401)
        self.assert_rejected(client_with(self.tokens), 'token/refresh')

    def test_pre_logout_refreshed_access_rejected(self):
        """Every access token minted for the revoked session is invalidated."""
        response = post(self.client, 'token/refresh')
        self.assertEqual(response.status_code, 200)
        saved = {'access': response.cookies['access_token'].value}
        self.assert_logout_success(self.tokens)
        self.assert_protected(saved, 401)

    def test_same_user_session_isolation(self):
        """Revocation leaves another login's access and refresh valid."""
        other = generate_tokens(self.user)
        self.assert_logout_success(self.tokens)
        self.assert_protected(other)
        self.assertEqual(post(client_with(other), 'token/refresh').status_code,
                         200)

    def test_other_user_session_isolation(self):
        """Revocation never invalidates an unrelated user's session."""
        other_user = make_user('bob')
        other = generate_tokens(other_user)
        self.assert_logout_success(self.tokens)
        self.assert_protected(other, user=other_user)
        self.assertEqual(post(client_with(other), 'token/refresh').status_code,
                         200)
