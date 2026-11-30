
from django.core.exceptions import ValidationError
from rest_framework import serializers

from .models import Quiz, Question
from .utils import normalize_youtube_url


class QuestionSerializer(serializers.ModelSerializer):
    """Serialize quiz questions for API responses."""

    class Meta:
        model = Question
        fields = (
            'id',
            'question_title',
            'question_options',
            'answer',
            'created_at',
            'updated_at',
        )
        read_only_fields = fields


class QuizSerializer(serializers.ModelSerializer):
    """Serialize quizzes with their related questions."""

    questions = serializers.SerializerMethodField()

    class Meta:
        model = Quiz
        fields = (
            'id',
            'title',
            'description',
            'created_at',
            'updated_at',
            'video_url',
            'questions',
        )
        read_only_fields = fields

    def get_questions(self, obj):
        """Return related questions ordered by ID."""
        questions = obj.questions.order_by('id')
        return QuestionSerializer(questions, many=True).data


class QuizCreateSerializer(serializers.Serializer):
    """Validate input for quiz creation."""

    url = serializers.JSONField()

    def validate_url(self, value):
        """Validate and normalize the submitted YouTube URL."""
        try:
            return normalize_youtube_url(value)
        except ValidationError as error:
            raise serializers.ValidationError(error.messages) from error


class QuestionReadSerializer(QuestionSerializer):
    """Serialize questions for quiz retrieval."""

    class Meta(QuestionSerializer.Meta):
        fields = (
            'id',
            'question_title',
            'question_options',
            'answer',
        )
        read_only_fields = fields


class QuizReadSerializer(QuizSerializer):
    """Serialize quizzes with prefetched questions."""

    questions = QuestionReadSerializer(many=True, read_only=True)
