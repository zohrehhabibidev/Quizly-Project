from urllib.parse import urlsplit

from django.conf import settings
from django.http import JsonResponse


SAFE_METHODS = ('GET', 'HEAD', 'OPTIONS', 'TRACE')


def requires_origin_check(request):
    """Identify API requests requiring CSRF origin protection."""
    return (
        request.path_info.startswith('/api/')
        and request.method not in SAFE_METHODS
    )


def get_request_origin(request):
    """Extract the origin from Origin or Referer headers."""
    origin = request.headers.get('Origin')
    if origin is not None:
        return origin
    try:
        referer = urlsplit(request.headers.get('Referer', ''))
        if referer.scheme not in ('http', 'https') or not referer.hostname:
            return None
        return f'{referer.scheme}://{referer.netloc}'
    except ValueError:
        return None


def is_trusted_origin(request):
    """Check whether the request comes from a trusted origin."""
    origin = get_request_origin(request)
    own_origin = f'{request.scheme}://{request.get_host()}'
    allowed_origins = [own_origin, *settings.CORS_ALLOWED_ORIGINS]
    return origin in allowed_origins


class ApiOriginMiddleware:
    """Protect unsafe API requests against cross-site forgery."""

    def __init__(self, get_response):
        """Store the next response handler."""
        self.get_response = get_response

    def __call__(self, request):
        """Reject unsafe API requests from untrusted origins."""
        if requires_origin_check(request) and not is_trusted_origin(request):
            return JsonResponse(
                {'detail': 'CSRF origin verification failed.'},
                status=403,
            )
        return self.get_response(request)
