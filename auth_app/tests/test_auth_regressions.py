"""Batch 1: official auth contracts plus labeled project-policy regressions."""

from django.contrib.auth import get_user_model
from rest_framework_simplejwt.token_blacklist.models import OutstandingToken
from rest_framework_simplejwt.tokens import AccessToken

from .contracts import LOGIN_FAILURE, REFRESH_SUCCESS, REGISTER_SUCCESS
from .helpers import (
    AuthTestCase, NOW, PASSWORD, client_with, post, signed_claim,
)


class AuthRegressionTests(AuthTestCase):
    """Keep each regression independent of every other test method."""

    def registration_data(self):
        """Return fresh valid data distinct from the existing fixture user."""
        return {'username': 'new_user', 'email': 'new@example.com',
                'password': PASSWORD, 'confirmed_password': PASSWORD}

    def test_register_success(self):
        """Official 201 response persists a hashed password without cookies."""
        response = post(client_with(), 'register', self.registration_data())
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json(), REGISTER_SUCCESS)
        user = get_user_model().objects.get(username='new_user')
        self.assertTrue(user.check_password(PASSWORD))
        self.assertNotEqual(user.password, PASSWORD)
        self.assert_no_cookies(response)

    def assert_invalid_registration(self, data):
        """Require invalid input to return structured 400 without writes."""
        before = self.snapshot()
        response = post(client_with(), 'register', data)
        self.assertEqual(response.status_code, 400)
        self.assertIsInstance(response.json(), dict)
        self.assertTrue(response.json())
        self.assertEqual(self.snapshot(), before)
        self.assert_no_cookies(response)

    def test_register_required_fields(self):
        """Each missing or blank required field is rejected independently."""
        for field in self.registration_data():
            for missing in (True, False):
                with self.subTest(field=field, missing=missing):
                    data = self.registration_data()
                    if missing:
                        data.pop(field)
                    else:
                        data[field] = ''
                    self.assert_invalid_registration(data)

    def test_register_invalid_and_duplicate_fields(self):
        """Reject duplicates, invalid email and mismatched passwords."""
        cases = {'username': self.user.username, 'email': self.user.email,
                 'confirmed_password': 'different', 'password': 'different'}
        for field, value in cases.items():
            with self.subTest(field=field):
                data = self.registration_data()
                data[field] = value
                self.assert_invalid_registration(data)
        data = self.registration_data()
        data['email'] = 'invalid-email'
        self.assert_invalid_registration(data)

    def test_register_password_validators(self):
        """Exercise short, common, numeric and user-similar passwords."""
        for password in ('x', 'password', '1728394056', 'new_user'):
            with self.subTest(password=password):
                data = self.registration_data()
                data.update(password=password, confirmed_password=password)
                self.assert_invalid_registration(data)

    def test_login_success_contract(self):
        """Official login body identifies the user and sets both cookies."""
        response = post(client_with(), 'login', self.credentials())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            'detail': 'Login successfully!', 'user': {
                'id': self.user.pk, 'username': self.user.username,
                'email': self.user.email,
            },
        })
        self.assertEqual(set(response.cookies),
                         {'access_token', 'refresh_token'})

    def credentials(self):
        """Return valid credentials without sharing mutable request data."""
        return {'username': self.user.username, 'password': PASSWORD}

    def test_login_invalid_credentials(self):
        """Policy: all malformed credentials share a generic 401 response."""
        cases = ({}, {'username': 'missing', 'password': PASSWORD},
                 {'username': self.user.username, 'password': 'wrong'},
                 {'username': self.user.username}, {'password': PASSWORD})
        for data in cases:
            with self.subTest(data=data):
                before = self.snapshot()
                response = post(client_with(), 'login', data)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json(), LOGIN_FAILURE)
                self.assert_no_cookies(response)
                self.assertEqual(self.snapshot(), before)

    def test_login_inactive_user(self):
        """Inactive accounts cannot obtain cookies or outstanding tokens."""
        self.user.is_active = False
        self.user.save(update_fields=['is_active'])
        response = post(client_with(), 'login', self.credentials())
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), LOGIN_FAILURE)
        self.assertEqual(OutstandingToken.objects.count(), 1)
        self.assert_no_cookies(response)

    def test_password_whitespace(self):
        """Registration and login preserve intentional password whitespace."""
        data = self.registration_data()
        spaced = f' {PASSWORD} '
        data.update(password=spaced, confirmed_password=spaced)
        registered = post(client_with(), 'register', data)
        self.assertEqual(registered.status_code, 201)
        credentials = {'username': data['username'], 'password': spaced}
        self.assert_login_status(credentials, 200)
        credentials['password'] = PASSWORD
        self.assert_login_status(credentials, 401)

    def assert_login_status(self, credentials, status):
        """Send independent credentials and assert the resulting status."""
        response = post(client_with(), 'login', credentials)
        self.assertEqual(response.status_code, status)

    def test_login_cookie_policy(self):
        """Check HttpOnly and configured cookie attributes for each token."""
        response = post(client_with(), 'login', self.credentials())
        for kind in ('access', 'refresh'):
            with self.subTest(kind=kind):
                self.assert_cookie_policy(response.cookies[f'{kind}_token'],
                                          kind)

    def test_refresh_cookie_policy(self):
        """Refreshed access cookies obey the configured login policy."""
        response = post(self.client, 'token/refresh')
        self.assertEqual(response.status_code, 200)
        self.assert_cookie_policy(response.cookies['access_token'], 'access')

    def test_refresh_success_and_reuse(self):
        """Official refresh body and policy preserve the refresh cookie."""
        original = self.client.cookies['refresh_token'].value
        for attempt in range(3):
            with self.subTest(attempt=attempt):
                response = post(self.client, 'token/refresh')
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), REFRESH_SUCCESS)
                self.assertEqual(set(response.cookies), {'access_token'})
                token = AccessToken(response.cookies['access_token'].value)
                self.assertEqual(str(token['user_id']), str(self.user.pk))
                self.assertEqual(self.client.cookies['refresh_token'].value,
                                 original)

    def test_refresh_missing_cookie(self):
        """Policy: missing/empty cookies return the documented status."""
        for tokens in ({}, {'refresh': ''}):
            response = self.assert_rejected(client_with(tokens),
                                            'token/refresh')
            self.assertEqual(response.json(),
                             {'detail': 'Refresh token is missing.'})

    def test_refresh_invalid_cookie(self):
        """Reject bad signatures, expired JWTs and access substitution."""
        expired = signed_claim(self.tokens, 'refresh', 'exp',
                               int(NOW.timestamp()))
        for raw in ('invalid', self.tokens['access'], expired):
            response = self.assert_rejected(client_with({'refresh': raw}),
                                            'token/refresh')
            self.assertEqual(response.json(),
                             {'detail': 'Invalid refresh token.'})

    def test_public_auth_ignores_stale_access(self):
        """Stale access cannot block registration, login or refresh."""
        self.client.cookies['access_token'] = 'invalid'
        response = post(self.client, 'register', self.registration_data())
        self.assertEqual(response.status_code, 201)
        self.assertEqual(post(self.client, 'login', self.credentials())
                         .status_code, 200)
        self.client.cookies['access_token'] = 'invalid'
        self.assertEqual(post(self.client, 'token/refresh').status_code, 200)

    def test_auth_methods(self):
        """Auth endpoints reject GET even with valid cookies."""
        for endpoint in ('register', 'login', 'logout', 'token/refresh'):
            with self.subTest(endpoint=endpoint):
                response = self.client.get(f'/api/{endpoint}/')
                self.assertEqual(response.status_code, 405)
