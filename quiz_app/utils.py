
import re
from urllib.parse import parse_qs, urlsplit

from django.core.exceptions import ValidationError
from django.db.models import Prefetch

from .models import Question, Quiz


YOUTUBE_HOSTS = {'youtube.com', 'www.youtube.com', 'm.youtube.com'}
SHORT_HOST = 'youtu.be'


def validate_raw_url(url):
    """Reject invalid types, raw lengths, controls and percent escapes."""
    if not isinstance(url, str) or len(url) > 500:
        raise ValidationError('Invalid YouTube URL.')
    if any(ord(char) < 32 or ord(char) == 127 for char in url):
        raise ValidationError('Invalid YouTube URL.')
    if re.search(r'%(?![A-Fa-f0-9]{2})', url):
        raise ValidationError('Invalid YouTube URL.')


def parse_youtube_url(url):
    """Validate raw input and parse a supported HTTPS URL structure."""
    validate_raw_url(url)
    url = url.strip(' ')
    if any(char.isspace() for char in url):
        raise ValidationError('Invalid YouTube URL.')
    try:
        parsed = urlsplit(url)
    except ValueError as error:
        raise ValidationError('Invalid YouTube URL.') from error
    if parsed.scheme != 'https':
        raise ValidationError('Only HTTPS YouTube URLs are allowed.')
    return parsed


def extract_video_id(parsed):
    """Extract the video ID from a supported YouTube URL."""
    video_ids = parse_qs(parsed.query, keep_blank_values=True).get('v', [])
    if parsed.netloc.lower() in YOUTUBE_HOSTS:
        if parsed.path == '/watch':
            if len(video_ids) == 1:
                return video_ids[0]
    elif parsed.netloc.lower() == SHORT_HOST and not video_ids:
        return parsed.path.removeprefix('/')
    raise ValidationError('Unsupported YouTube URL.')


def normalize_youtube_url(url):
    """Return a canonical URL for a valid YouTube video ID."""
    parsed = parse_youtube_url(url)
    video_id = extract_video_id(parsed)
    if not re.fullmatch(r'[A-Za-z0-9_-]{11}', video_id):
        raise ValidationError('Invalid YouTube video ID.')
    return f'https://www.youtube.com/watch?v={video_id}'


def get_quiz_queryset():
    """Return quizzes with ordered, prefetched questions."""
    questions = Question.objects.order_by('id')
    return Quiz.objects.prefetch_related(
        Prefetch('questions', queryset=questions)
    ).order_by('-created_at', '-id')
