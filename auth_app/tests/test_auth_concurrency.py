"""Batch 6: deterministic interleavings on separate database connections.

SQLite checks deliberately serialize writes after synchronizing validation.
They prove application ordering and post-revocation denial, not simultaneous
writer behavior, production-backend locking, or linearizable refresh/logout.
Timeouts only bound deadlocks; no sleeps or latency-dependent assertions.
"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, current_thread, main_thread
from unittest.mock import patch

from django.db import connection
from django.test import TransactionTestCase
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken

from auth_app.utils import get_logout_session, revoke_session
from auth_app.utils import validate_token_session

from .contracts import LOGOUT_SUCCESS
from .helpers import AuthFixtures, client_with, post


def await_event(event):
    """Fail explicitly if another request never reaches its checkpoint."""
    if not event.wait(timeout=10):
        raise AssertionError('Concurrent request checkpoint timed out.')


def worker_post(tokens, endpoint, start=None):
    """Execute one local request using its own thread-local DB connection."""
    try:
        if start is not None:
            await_event(start)
        client = client_with(tokens)
        response = post(client, endpoint)
        return response
    finally:
        connection.close()


class RefreshGate:
    """Pause a worker after successful real session validation."""

    def __init__(self):
        """Create explicit reached/release synchronization points."""
        self.reached = Event()
        self.release = Event()

    def __call__(self, token):
        """Complete real validation before pausing the refresh worker."""
        session = validate_token_session(token)
        if current_thread() is not main_thread():
            self.reached.set()
            await_event(self.release)
        return session


class LogoutGate:
    """Synchronize two validated logouts and order their real writes."""

    def __init__(self):
        """Keep a shared validation barrier and first-commit event."""
        self.validated = Barrier(2, timeout=10)
        self.first_done = Event()

    def resolve(self, access, refresh):
        """Require both requests to validate before either can revoke."""
        session = get_logout_session(access, refresh)
        self.validated.wait()
        return session

    def revoke(self, session):
        """Serialize actual writes to avoid claiming SQLite writer coverage."""
        if current_thread().name.endswith('_1'):
            await_event(self.first_done)
            return revoke_session(session)
        try:
            return revoke_session(session)
        finally:
            self.first_done.set()


class AuthConcurrencyTests(AuthFixtures, TransactionTestCase):
    """Commit fixtures so independent worker connections can read them."""

    def test_logout_completes_before_refresh(self):
        """A refresh released only after logout completes must return 401."""
        start = Event()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(worker_post, self.tokens,
                                 'token/refresh', start)
            try:
                response = post(self.client, 'logout')
                self.assertEqual(response.status_code, 200)
            finally:
                start.set()
            result = future.result(timeout=15)
        self.assertEqual(result.status_code, 401)
        self.assert_no_cookies(result)

    def run_overlapping_refresh(self):
        """Pause validated refresh until the main request has logged out."""
        gate = RefreshGate()
        target = 'auth_app.utils.validate_token_session'
        with patch(target, side_effect=gate), ThreadPoolExecutor(1) as pool:
            future = pool.submit(worker_post, self.tokens, 'token/refresh')
            try:
                await_event(gate.reached)
                self.assertEqual(post(self.client, 'logout').status_code, 200)
            finally:
                gate.release.set()
            return future.result(timeout=15)

    def test_refresh_validates_before_logout(self):
        """Overlapping refresh may return an already-revoked access token."""
        response = self.run_overlapping_refresh()
        self.assertEqual(response.status_code, 200)
        tokens = {'access': response.cookies['access_token'].value}
        self.assert_protected(tokens, 401)

    def run_validated_logouts(self):
        """Run two requests that finish validation before either writes."""
        gate = LogoutGate()
        self.enterContext(patch('auth_app.views.get_logout_session',
                                side_effect=gate.resolve))
        self.enterContext(patch('auth_app.views.revoke_session',
                                side_effect=gate.revoke))
        with ThreadPoolExecutor(2, thread_name_prefix='card15') as pool:
            first = pool.submit(worker_post, self.tokens, 'logout')
            second = pool.submit(worker_post, self.tokens, 'logout')
            return first.result(timeout=15), second.result(timeout=15)

    def test_concurrent_validated_logouts(self):
        """Already-validated logout is idempotent at the write step."""
        responses = self.run_validated_logouts()
        for response in responses:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), LOGOUT_SUCCESS)
            self.assertEqual(set(response.cookies),
                             {'access_token', 'refresh_token'})
        self.assertEqual(BlacklistedToken.objects.count(), 1)
        self.assert_protected(self.tokens, 401)
        self.assert_rejected(client_with(self.tokens), 'token/refresh')

    def test_second_logout_starts_after_revocation(self):
        """A subsequent worker observes revocation and returns policy 401."""
        self.assertEqual(post(self.client, 'logout').status_code, 200)
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(worker_post, self.tokens, 'logout')
            response = future.result(timeout=15)
        self.assertEqual(response.status_code, 401)
        self.assert_no_cookies(response)
        self.assertEqual(BlacklistedToken.objects.count(), 1)
