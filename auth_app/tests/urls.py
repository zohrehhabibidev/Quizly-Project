"""Local test URL configuration; adds no production routes."""

from django.http import JsonResponse
from django.urls import include, path
from django.views.decorators.csrf import csrf_exempt
from rest_framework.response import Response
from rest_framework.views import APIView


class ProtectedProbe(APIView):
    """Exercise configured cookie authentication and default permission."""

    def get(self, request):
        """Identify the authenticated user without application data."""
        return Response({'user_id': request.user.pk})


@csrf_exempt
def public_probe(request):
    """Isolate origin middleware from Django's separate CSRF-token checks."""
    return JsonResponse({'ok': True})


urlpatterns = [
    path('api/', include('auth_app.urls')),
    path('api/protected/', ProtectedProbe.as_view()),
    path('api/probe/', public_probe),
    path('outside/', public_probe),
]
