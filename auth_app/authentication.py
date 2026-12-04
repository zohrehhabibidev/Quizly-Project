from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError

from .utils import validate_token_session


class CookieJWTAuthentication(JWTAuthentication):
    """Authenticate users through JWT cookies."""

    def get_validated_token(self, raw_token):
        """Reject malformed claims while preserving JWT error responses."""
        try:
            return super().get_validated_token(raw_token)
        except (
            KeyError, TypeError, ValueError, OverflowError, OSError
        ) as exc:
            raise InvalidToken('Invalid token claims.') from exc

    def authenticate(self, request):
        """Validate the access token and its session."""
        raw_token = request.COOKIES.get('access_token')
        if raw_token is None:
            return None
        validated_token = self.get_validated_token(raw_token)
        try:
            validate_token_session(validated_token)
        except TokenError as exc:
            raise InvalidToken('Invalid token session.') from exc
        return self.get_user(validated_token), validated_token
