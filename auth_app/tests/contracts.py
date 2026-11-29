"""Contract provenance and explicit project-policy regression expectations.

Official success/status contracts: student-confirmed transcription recorded in
https://trello.com/c/EeZaNmxj (Card 02), logout alignment in
https://trello.com/c/2wwJEmVu (Card 15). Original source is unavailable here.
Official error bodies, TTL, cookie flags beyond HttpOnly, session format,
fallback logout and concurrency ordering are unspecified. Assertions for these
are project-policy regressions authorized by the requested matrix, not official
acceptance criteria. No production quiz ownership contract is exercised here.
"""

REGISTER_SUCCESS = {'detail': 'User created successfully!'}
REFRESH_SUCCESS = {'detail': 'Token refreshed'}
LOGOUT_SUCCESS = {
    'detail': (
        'Log-Out successfully! All Tokens will be deleted. '
        'Refresh token is now invalid.'
    ),
}
LOGIN_FAILURE = {'detail': 'Invalid username or password.'}
LOGOUT_FAILURE = {'detail': 'Logout failed. Please try again.'}
LOGOUT_UNAUTHORIZED = {'detail': 'Invalid token session.'}
ORIGIN_FAILURE = {'detail': 'CSRF origin verification failed.'}
