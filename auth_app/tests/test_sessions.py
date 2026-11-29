"""Batch 2: project-policy session identity, expiry and ownership."""

from datetime import timedelta

from rest_framework_simplejwt.token_blacklist.models import OutstandingToken
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from auth_app.utils import generate_tokens

from .helpers import (
    AuthTestCase, NOW, client_with, make_user, post, signed_claim,
)


class SessionTests(AuthTestCase):
    """Exercise real signatures and persisted sessions with a fixed clock."""

    def test_shared_session_and_persisted_refresh(self):
        """Both JWTs refer to the exact stored outstanding refresh token."""
        access = AccessToken(self.tokens['access'])
        refresh = RefreshToken(self.tokens['refresh'])
        session = OutstandingToken.objects.get(jti=refresh['jti'])
        self.assertEqual(access['session_id'], refresh['session_id'])
        self.assertEqual(refresh['session_id'], refresh['jti'])
        self.assertEqual(session.token, self.tokens['refresh'])
        self.assertEqual(session.user_id, self.user.pk)
        self.assertEqual(session.expires_at.timestamp(), refresh['exp'])

    def test_refresh_preserves_session(self):
        """Repeated refresh creates access tokens for the same session."""
        for attempt in range(3):
            with self.subTest(attempt=attempt):
                response = post(self.client, 'token/refresh')
                self.assertEqual(response.status_code, 200)
                access = AccessToken(response.cookies['access_token'].value)
                refresh = RefreshToken(self.tokens['refresh'])
                self.assertEqual(access['session_id'], refresh['jti'])
                self.assertLessEqual(access['exp'], refresh['exp'])
        self.assertEqual(OutstandingToken.objects.count(), 1)

    def test_initial_token_lifetimes(self):
        """Policy: initial lifetimes are five minutes and one day."""
        access = AccessToken(self.tokens['access'])
        refresh = RefreshToken(self.tokens['refresh'])
        self.assertEqual(access['exp'] - access['iat'], 300)
        self.assertEqual(refresh['exp'] - refresh['iat'], 86400)
        self.assertLessEqual(access['exp'], refresh['exp'])

    def test_access_capped_at_refresh_expiration(self):
        """Refreshing near expiry cannot extend access past its session."""
        expiration = int(NOW.timestamp()) + 30
        raw = signed_claim(self.tokens, 'refresh', 'exp', expiration)
        response = post(client_with({'refresh': raw}), 'token/refresh')
        self.assertEqual(response.status_code, 200)
        access = AccessToken(response.cookies['access_token'].value)
        self.assertEqual(access['exp'], expiration)

    def test_access_expiration_boundary(self):
        """A JWT is valid one second before expiry and invalid at/after it."""
        for seconds, status in ((1, 200), (0, 401), (-1, 401)):
            with self.subTest(seconds=seconds):
                raw = signed_claim(self.tokens, 'access', 'exp',
                                   int(NOW.timestamp()) + seconds)
                self.assert_protected({'access': raw}, status)

    def test_refresh_expiration_boundary(self):
        """Refresh rejects expiration equal to the controlled current time."""
        for seconds, status in ((1, 200), (0, 401), (-1, 401)):
            with self.subTest(seconds=seconds):
                raw = signed_claim(self.tokens, 'refresh', 'exp',
                                   int(NOW.timestamp()) + seconds)
                response = post(client_with({'refresh': raw}), 'token/refresh')
                self.assertEqual(response.status_code, status)

    def test_session_expiration_boundary(self):
        """Session expiry independently limits still-unexpired signed JWTs."""
        session = OutstandingToken.objects.get(user=self.user)
        for seconds, status in ((1, 200), (0, 401), (-1, 401)):
            with self.subTest(seconds=seconds):
                session.expires_at = NOW + timedelta(seconds=seconds)
                session.save(update_fields=['expires_at'])
                self.assert_protected(self.tokens, status)
                response = post(client_with(self.tokens), 'token/refresh')
                self.assertEqual(response.status_code, status)

    def assert_session_invalid(self, tokens):
        """Require all session-consuming endpoints to reject without writes."""
        self.assert_protected(tokens, 401)
        self.assert_rejected(client_with(tokens), 'token/refresh')
        self.assert_rejected(client_with(tokens), 'logout')

    def test_missing_session(self):
        """Deleting the outstanding record invalidates both signed cookies."""
        OutstandingToken.objects.all().delete()
        self.assert_session_invalid(self.tokens)

    def test_session_owner_mismatch(self):
        """Correctly signed cookies cannot borrow another user's session."""
        other = make_user('bob')
        forged = {kind: signed_claim(self.tokens, kind, 'user_id', other.pk)
                  for kind in ('access', 'refresh')}
        self.assert_session_invalid(forged)

    def test_inactive_user_session(self):
        """A deactivated account loses access, refresh and logout authority."""
        self.user.is_active = False
        self.user.save(update_fields=['is_active'])
        self.assert_session_invalid(self.tokens)

    def test_deleted_user_session(self):
        """Deleting the user prevents reuse of either surviving raw cookie."""
        self.user.delete()
        self.assert_session_invalid(self.tokens)

    def test_new_logins_have_distinct_sessions(self):
        """Sessions differ even when two logins share a user and timestamp."""
        other = generate_tokens(self.user)
        first = RefreshToken(self.tokens['refresh'])
        second = RefreshToken(other['refresh'])
        self.assertNotEqual(first['session_id'], second['session_id'])
        self.assertEqual(OutstandingToken.objects.count(), 2)
        self.assert_protected(other)

    def test_default_authentication_requires_cookie(self):
        """Missing cookies and Authorization-only requests fail."""
        self.assert_protected({}, 401)
        client = client_with()
        bearer = f"Bearer {self.tokens['access']}"
        client.credentials(HTTP_AUTHORIZATION=bearer)
        self.assertEqual(client.get('/api/protected/').status_code, 401)

    def test_refresh_user_id_integer_and_string(self):
        """Policy permits both integer and ASCII decimal user identifiers."""
        for value in (self.user.pk, str(self.user.pk)):
            with self.subTest(value=value):
                raw = signed_claim(self.tokens, 'refresh', 'user_id', value)
                response = post(client_with({'refresh': raw}), 'token/refresh')
                self.assertEqual(response.status_code, 200)
