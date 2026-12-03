import logging

from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .permissions import IsQuizOwner
from .serializers import (
    QuizCreateSerializer,
    QuizReadSerializer,
    QuizSerializer,
    QuizUpdateSerializer,
)
from .services import persist_quiz, prepare_quiz
from .utils import get_quiz_queryset


logger = logging.getLogger(__name__)


def create_quiz_data(owner, video_url):
    """Prepare externally, then persist and serialize before atomic exit."""
    video_url, content = prepare_quiz(video_url)
    with transaction.atomic():
        quiz = persist_quiz(owner, video_url, content)
        return QuizSerializer(quiz).data


class QuizCreateView(APIView):
    """List owned quizzes and create new quizzes."""

    def get(self, request):
        """Return all quizzes owned by the current user."""
        quizzes = get_quiz_queryset().filter(owner=request.user)
        serializer = QuizReadSerializer(quizzes, many=True)
        return Response(serializer.data)

    def post(self, request):
        """Validate input and generate a quiz for the current user."""
        serializer = QuizCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            data = create_quiz_data(
                request.user, serializer.validated_data['url'])
        except Exception:
            logger.error('Quiz creation failed.')
            return Response(
                {'detail': 'Quiz generation failed.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        return Response(data, status=status.HTTP_201_CREATED)


class QuizDetailView(APIView):
    """Manage a single quiz owned by the current user."""

    permission_classes = [IsAuthenticated, IsQuizOwner]

    def get_owned_quiz(self, request, pk):
        """Retrieve a quiz and verify its ownership."""
        if not 1 <= pk <= 2**63 - 1:
            raise Http404
        quiz = get_object_or_404(get_quiz_queryset(), pk=pk)
        self.check_object_permissions(request, quiz)
        return quiz

    def get(self, request, pk):
        """Return the requested quiz."""
        quiz = self.get_owned_quiz(request, pk)
        return Response(QuizReadSerializer(quiz).data)

    def patch(self, request, pk):
        """Partially update an owned quiz."""
        quiz = self.get_owned_quiz(request, pk)
        serializer = QuizUpdateSerializer(
            quiz, data=request.data, partial=True
        )
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            if serializer.validated_data:
                serializer.save()
                quiz.refresh_from_db(
                    fields=[field.attname for field in quiz._meta.fields])
            return Response(QuizReadSerializer(quiz).data)

    def delete(self, request, pk):
        """Permanently delete an owned quiz."""
        quiz = self.get_owned_quiz(request, pk)
        quiz.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
