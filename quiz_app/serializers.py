
from rest_framework import serializers

from .models import Quiz, Question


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
