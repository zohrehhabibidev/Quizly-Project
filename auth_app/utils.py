from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken
from rest_framework_simplejwt.token_blacklist.models import OutstandingToken
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

User = get_user_model()


@transaction.atomic
def create_session_refresh_token(user):
    """Create and store a refresh token with a session ID."""
    refresh = RefreshToken.for_user(user)
    refresh['session_id'] = refresh['jti']
    OutstandingToken.objects.filter(jti=refresh['jti']).update(
        token=str(refresh)
    )
    return refresh


def create_session_access_token(refresh):
    """Create an access token limited to the session lifetime."""
    access = refresh.access_token
    access['exp'] = min(access['exp'], refresh['exp'])
    return access


def generate_tokens(user):
    """Generate access and refresh tokens for a user."""
    refresh = create_session_refresh_token(user)
    return {
        'access': str(create_session_access_token(refresh)),
        'refresh': str(refresh),
    }


def get_session_id(token):
    """Return a valid session identifier."""
    session_id = token.get('session_id')
    if not isinstance(session_id, str) or len(session_id) != 32:
        raise TokenError('Invalid session ID.')
    if any(char not in '0123456789abcdef' for char in session_id):
        raise TokenError('Invalid session ID.')
    return session_id


def validate_token_session(token):
    """Ensure the token belongs to an active session."""
    session_id = get_session_id(token)
    session = OutstandingToken.objects.filter(
        jti=session_id, expires_at__gt=timezone.now(),
        user__is_active=True
    ).first()
    if session is None or str(session.user_id) != str(token.get('user_id')):
        raise TokenError('Invalid token session.')
    if BlacklistedToken.objects.filter(token=session).exists():
        raise TokenError('Token session is revoked.')
    return session


def get_valid_access_session(raw_token):
    """Return the session of a valid access token."""
    if not raw_token:
        return None
    try:
        token = parse_auth_token(AccessToken, raw_token)
        return validate_token_session(token)
    except TokenError:
        return None


def get_valid_refresh_session(raw_token):
    """Return the session of a valid refresh token."""
    if not raw_token:
        return None
    try:
        token = parse_auth_token(RefreshToken, raw_token)
        validate_refresh_user(token)
        return validate_token_session(token)
    except TokenError:
        return None


def get_logout_session(access_token, refresh_token):
    """Identify the session to revoke during logout."""
    access_session = get_valid_access_session(access_token)
    refresh_session = get_valid_refresh_session(refresh_token)
    if access_session and refresh_session:
        if access_session.pk != refresh_session.pk:
            raise TokenError('Token sessions do not match.')
    session = access_session or refresh_session
    if session is None:
        raise TokenError('No valid session.')
    return session


def revoke_session(session):
    """Revoke the session through the token blacklist."""
    BlacklistedToken.objects.get_or_create(token=session)


def get_logout_error_response():
    """Build a logout failure response without changing cookies."""
    return Response(
        {'detail': 'Logout failed. Please try again.'},
        status=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )


def parse_auth_token(token_class, raw_token):
    """Normalize malformed claims without masking database failures."""
    try:
        return token_class(raw_token)
    except (KeyError, TypeError, ValueError, OverflowError, OSError) as exc:
        raise TokenError('Invalid token claims.') from exc


def clear_auth_cookies(response):
    """Remove both authentication cookies."""
    for name in ('access_token', 'refresh_token'):
        response.delete_cookie(
            key=name,
            path='/',
            samesite=settings.AUTH_COOKIE_SAMESITE,
        )


def get_logout_response():
    """Build the successful logout response and clear cookies."""
    response = Response(
        {
            'detail': (
                'Log-Out successfully! All Tokens will be deleted. '
                'Refresh token is now invalid.'
            )
        },
        status=status.HTTP_200_OK,
    )
    clear_auth_cookies(response)
    return response


def set_auth_cookie(response, name, token, lifetime):
    """Set a secure authentication cookie."""
    response.set_cookie(
        key=name,
        value=token,
        max_age=int(lifetime.total_seconds()),
        httponly=True,
        secure=settings.AUTH_COOKIE_SECURE,
        samesite=settings.AUTH_COOKIE_SAMESITE,
    )


def set_access_cookie(response, access_token):
    """Attach the access token cookie to the response."""
    set_auth_cookie(
        response, 'access_token', access_token,
        settings.SIMPLE_JWT['ACCESS_TOKEN_LIFETIME']
    )


def set_auth_cookies(response, tokens):
    """Attach access and refresh cookies to the response."""
    set_auth_cookie(
        response, 'access_token', tokens['access'],
        settings.SIMPLE_JWT['ACCESS_TOKEN_LIFETIME']
    )
    set_auth_cookie(
        response, 'refresh_token', tokens['refresh'],
        settings.SIMPLE_JWT['REFRESH_TOKEN_LIFETIME']
    )


def get_login_data(user):
    """Build the successful login response data."""
    return {
        'detail': 'Login successfully!',
        'user': {
            'id': user.id,
            'username': user.username,
            'email': user.email,
        }
    }


def get_refresh_response(access_token):
    """Build the successful token refresh response."""
    response = Response(
        {'detail': 'Token refreshed'},
        status=status.HTTP_200_OK
    )
    set_access_cookie(response, access_token)
    return response


def get_unauthorized_response(message):
    """Build an unauthorized response with an error message."""
    return Response(
        {'detail': message},
        status=status.HTTP_401_UNAUTHORIZED
    )


def refresh_access_token(refresh_token):
    """Generate an access token for a valid session."""
    refresh = parse_auth_token(RefreshToken, refresh_token)
    validate_refresh_user(refresh)
    validate_token_session(refresh)
    return str(create_session_access_token(refresh))


def validate_refresh_user(refresh):
    """Ensure the token belongs to an active user."""
    user_id = refresh.get('user_id')
    if type(user_id) not in (str, int):
        raise TokenError("Invalid user ID.")
    if isinstance(user_id, int) and not 1 <= user_id <= 2**63 - 1:
        raise TokenError("Invalid user ID.")
    value = str(user_id)
    if len(value) > 19 or not value.isascii() or not value.isdigit():
        raise TokenError("Invalid user ID.")
    if not 1 <= int(value) <= 2**63 - 1:
        raise TokenError("Invalid user ID.")
    if not User.objects.filter(id=user_id, is_active=True).exists():
        raise TokenError("User is not active or does not exist.")
