
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .serializers import QuizCreateSerializer, QuizSerializer
from .services import generate_quiz


class QuizCreateView(APIView):
    """Create a quiz from a validated YouTube URL."""

    def post(self, request):
        """Validate input and generate a quiz for the current user."""
        serializer = QuizCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            quiz = generate_quiz(
                request.user, serializer.validated_data['url'])
        except NotImplementedError:
            return Response(
                {'detail': 'Quiz generation is not available yet.'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response(QuizSerializer(quiz).data,
                        status=status.HTTP_201_CREATED)
