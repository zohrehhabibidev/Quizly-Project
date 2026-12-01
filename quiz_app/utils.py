
import re
import wave
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from yt_dlp import YoutubeDL
from yt_dlp.utils import YoutubeDLError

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


class AudioExtractionError(RuntimeError):
    """Expose a safe failure message for audio preparation."""


class AudioLogger:
    """Suppress downloader output containing URLs or local paths."""

    def debug(self, message):
        """Discard external diagnostic messages."""
        pass

    warning = debug
    error = debug


def build_audio_options(directory):
    """Configure one audio download and FFmpeg WAV conversion."""
    return {
        'format': 'bestaudio/best', 'noplaylist': True,
        'outtmpl': str(Path(directory) / 'audio.%(ext)s'),
        'js_runtimes': {'node': {}}, 'socket_timeout': 30,
        'retries': 3, 'fragment_retries': 3, 'extractor_retries': 3,
        'file_access_retries': 3, 'concurrent_fragment_downloads': 1,
        'quiet': True, 'no_warnings': True, 'logger': AudioLogger(),
        'postprocessors': [{
            'key': 'FFmpegExtractAudio', 'preferredcodec': 'wav',
        }],
    }


def run_audio_operation(operation, *args):
    """Translate external failures without disclosing their diagnostics."""
    try:
        return operation(*args)
    except (OSError, YoutubeDLError, wave.Error, EOFError, ValueError):
        raise AudioExtractionError('Audio extraction failed.') from None


def download_audio(video_url, directory):
    """Download a canonical single video and return its converted path."""
    video_url = normalize_youtube_url(video_url)
    try:
        with YoutubeDL(build_audio_options(directory)) as downloader:
            result = downloader.download([video_url])
    except (OSError, YoutubeDLError, ValueError):
        raise AudioExtractionError('Audio extraction failed.') from None
    if result:
        raise AudioExtractionError('Audio extraction failed.')
    return Path(directory) / 'audio.wav'


def read_audio_frames(audio_path):
    """Check every PCM frame using bounded memory, including truncation."""
    with wave.open(str(audio_path), 'rb') as audio:
        frame_size = audio.getnchannels() * audio.getsampwidth()
        remaining = audio.getnframes()
        if not remaining or audio.getframerate() <= 0:
            raise AudioExtractionError('Invalid audio file.')
        while remaining:
            count = min(remaining, 65536)
            if len(audio.readframes(count)) != count * frame_size:
                raise AudioExtractionError('Invalid audio file.')
            remaining -= count


def validate_audio_file(audio_path):
    """Reject missing, empty, unsupported or truncated WAV files."""
    run_audio_operation(read_audio_frames, audio_path)


@contextmanager
def extract_audio(video_url):
    """Yield validated audio until consumption ends, then remove all files."""
    video_url = normalize_youtube_url(video_url)
    temporary = run_audio_operation(TemporaryDirectory)
    try:
        audio_path = run_audio_operation(
            download_audio, video_url, temporary.name)
        validate_audio_file(audio_path)
        yield audio_path
    finally:
        run_audio_operation(temporary.cleanup)
