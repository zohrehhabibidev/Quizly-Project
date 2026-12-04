from django.db import transaction

from .models import Question, Quiz
from .serializers import QuizSerializer
from .utils import (
    extract_audio, generate_quiz_content, normalize_youtube_url,
    transcribe_audio,
)


def create_quiz_data(owner, video_url):
    """Prepare externally, then persist and serialize before atomic exit."""
    video_url, content = prepare_quiz(video_url)
    with transaction.atomic():
        quiz = persist_quiz(owner, video_url, content)
        return QuizSerializer(quiz).data


def generate_quiz(owner, video_url):
    """Generate and persist a quiz for the authenticated owner."""
    video_url, content = prepare_quiz(video_url)
    return persist_quiz(owner, video_url, content)


def prepare_quiz(video_url):
    """Return a canonical URL and validated content after resource cleanup."""
    video_url = normalize_youtube_url(video_url)
    with extract_audio(video_url) as audio_path:
        transcript = transcribe_audio(audio_path)
    return video_url, generate_quiz_content(transcript)


def persist_quiz(owner, video_url, content):
    """Persist in order; content must already satisfy generated validation."""
    with transaction.atomic():
        quiz = Quiz.objects.create(
            owner=owner, video_url=video_url, title=content['title'],
            description=content['description'],
        )
        for question in content['questions']:
            Question.objects.create(quiz=quiz, **question)
    return quiz
