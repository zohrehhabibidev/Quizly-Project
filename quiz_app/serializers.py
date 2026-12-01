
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


class QuizUpdateSerializer(serializers.ModelSerializer):
    """Validate editable quiz fields."""

    class Meta:
        model = Quiz
        fields = ('title', 'description')

    def to_internal_value(self, data):
        """Reject unknown, repeated and unsafe fields before coercion."""
        if isinstance(data, dict):
            for field, value in data.items():
                if hasattr(data, 'getlist') and len(data.getlist(field)) != 1:
                    raise serializers.ValidationError(
                        {field: 'Repeated fields are not allowed.'})
                self.validate_input_field(field, value)
        return super().to_internal_value(data)

    def validate_input_field(self, field, value):
        """Require editable strings without markup or unsafe controls."""
        if field not in self.fields:
            raise serializers.ValidationError(
                {field: 'This field is not editable.'})
        if not isinstance(value, str):
            raise serializers.ValidationError({field: 'Expected a string.'})
        if '<' in value or '>' in value:
            raise serializers.ValidationError({field: 'HTML is not allowed.'})
        allowed_controls = '\t\r\n' if field == 'description' else ''
        if any((ord(char) < 32 or 127 <= ord(char) <= 159)
               and char not in allowed_controls for char in value):
            raise serializers.ValidationError(
                {field: 'Control characters are not allowed.'})

    def update(self, instance, validated_data):
        """Save only the submitted quiz fields."""
        for field, value in validated_data.items():
            setattr(instance, field, value)
        instance.save(
            update_fields=[*validated_data, 'updated_at']
        )
        return instance
