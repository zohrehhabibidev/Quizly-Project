
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase

from ..utils import normalize_youtube_url


VIDEO_ID = 'dQw4w9WgXcQ'
VALID_URL = f'https://www.youtube.com/watch?v={VIDEO_ID}'


class YouTubeURLTests(SimpleTestCase):
    """Test YouTube URL validation and normalization."""

    def test_standard_urls(self):
        """Accept supported YouTube domains."""
        for host in ('youtube.com', 'www.youtube.com', 'm.youtube.com'):
            with self.subTest(host=host):
                url = f'https://{host}/watch?v={VIDEO_ID}'
                self.assertEqual(normalize_youtube_url(url), VALID_URL)

    def test_short_url(self):
        """Normalize a shortened YouTube URL."""
        url = f'https://youtu.be/{VIDEO_ID}'
        self.assertEqual(normalize_youtube_url(url), VALID_URL)

    def test_additional_parameters(self):
        """Remove unnecessary query parameters and fragments."""
        url = f'{VALID_URL}&t=30&si=example#fragment'
        self.assertEqual(normalize_youtube_url(url), VALID_URL)

    def test_surrounding_whitespace(self):
        """Remove surrounding whitespace."""
        self.assertEqual(
            normalize_youtube_url(f'  {VALID_URL}  '),
            VALID_URL,
        )

    def test_invalid_input_types(self):
        """Reject non-string input values."""
        for value in (None, 123, True, [], {}, 1.5):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    normalize_youtube_url(value)

    def test_empty_urls(self):
        """Reject empty or whitespace-only URLs."""
        for url in ('', ' ', '\t', '\n'):
            with self.subTest(url=url):
                with self.assertRaises(ValidationError):
                    normalize_youtube_url(url)

    def test_invalid_schemes(self):
        """Reject URLs without an allowed HTTPS scheme."""
        for scheme in ('http:', 'ftp:', 'file:', ''):
            with self.subTest(scheme=scheme):
                url = f'{scheme}//youtube.com/watch?v={VIDEO_ID}'
                with self.assertRaises(ValidationError):
                    normalize_youtube_url(url)

    def test_invalid_hosts(self):
        """Reject external, deceptive and internal hosts."""
        hosts = (
            'example.com', 'youtube.com.example.com',
            'fake-youtube.com', 'localhost', '127.0.0.1',
            '192.168.1.1', '[::1]',
        )
        for host in hosts:
            with self.subTest(host=host):
                url = f'https://{host}/watch?v={VIDEO_ID}'
                with self.assertRaises(ValidationError):
                    normalize_youtube_url(url)

    def test_invalid_video_ids(self):
        """Reject missing or malformed video IDs."""
        for video_id in ('', 'abc', 'a' * 12, 'a' * 10, 'abc!defghij'):
            with self.subTest(video_id=video_id):
                url = f'https://youtube.com/watch?v={video_id}'
                with self.assertRaises(ValidationError):
                    normalize_youtube_url(url)

    def test_unsupported_paths(self):
        """Reject unsupported YouTube paths."""
        paths = ('/playlist', '/channel/example', '/shorts/abc', '/embed/abc')
        for path in paths:
            with self.subTest(path=path):
                with self.assertRaises(ValidationError):
                    normalize_youtube_url(f'https://youtube.com{path}')

    def test_credentials_and_ports(self):
        """Reject embedded credentials and explicit ports."""
        hosts = (
            'user:password@youtube.com', 'youtube.com@evil.com',
            'youtube.com:443', 'youtube.com:8080',
        )
        for host in hosts:
            with self.subTest(host=host):
                url = f'https://{host}/watch?v={VIDEO_ID}'
                with self.assertRaises(ValidationError):
                    normalize_youtube_url(url)

    def test_duplicate_video_ids(self):
        """Reject ambiguous video ID parameters."""
        for value in (VIDEO_ID, 'aaaaaaaaaaa', ''):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    normalize_youtube_url(f'{VALID_URL}&v={value}')

    def test_excessive_url_length(self):
        """Reject URLs exceeding the allowed length."""
        with self.assertRaises(ValidationError):
            normalize_youtube_url(f'{VALID_URL}&x={"a" * 500}')

    def test_malformed_urls(self):
        """Reject malformed URLs and internal control characters."""
        urls = (
            'https://[invalid',
            f'https://you\ttube.com/watch?v={VIDEO_ID}',
            f'https://youtube.com/watch?v={VIDEO_ID}\x00',
        )
        for url in urls:
            with self.subTest(url=url):
                with self.assertRaises(ValidationError):
                    normalize_youtube_url(url)

    def test_ascii_controls(self):
        """Reject every ASCII control before trimming or URL parsing."""
        for code in (*range(32), 127):
            for url in (chr(code) + VALID_URL, VALID_URL + chr(code)):
                with self.subTest(code=code, url=url):
                    with self.assertRaises(ValidationError):
                        normalize_youtube_url(url)

    def test_internal_whitespace(self):
        """Reject whitespace inside otherwise valid URLs."""
        for char in (' ', '\t', '\n', '\u00a0', '\u2003'):
            with self.subTest(char=char):
                with self.assertRaises(ValidationError):
                    normalize_youtube_url(f'{VALID_URL}&x=a{char}b')

    def test_unsupported_paths_with_valid_ids(self):
        """Reject unsupported paths even when all video IDs are valid."""
        paths = ('/watch/', '/playlist', '/channel', '/shorts', '/embed')
        for path in paths:
            for suffix in ('', f'/{VIDEO_ID}'):
                url = f'https://youtube.com{path}{suffix}?v={VIDEO_ID}&t=1'
                with self.subTest(url=url):
                    with self.assertRaises(ValidationError):
                        normalize_youtube_url(url)

    def test_short_url_extra_segments(self):
        """Reject additional short URL path segments and trailing slashes."""
        for suffix in ('/', '/extra', f'/{VIDEO_ID}'):
            url = f'https://youtu.be/{VIDEO_ID}{suffix}'
            with self.subTest(suffix=suffix):
                with self.assertRaises(ValidationError):
                    normalize_youtube_url(url)

    def test_raw_length_boundaries(self):
        """Count surrounding spaces in the 500-character raw limit."""
        for size in (499, 500, 501):
            for spaces in (0, 2):
                padding = 'a' * (size - len(VALID_URL) - 3 - spaces)
                url = f'{VALID_URL}&x={padding}'
                url = f' {url} ' if spaces else url
                with self.subTest(size=size, spaces=spaces):
                    self.assertEqual(len(url), size)
                    if size <= 500:
                        self.assertEqual(normalize_youtube_url(url), VALID_URL)
                    else:
                        with self.assertRaises(ValidationError):
                            normalize_youtube_url(url)

    def test_malformed_percent_escapes(self):
        """Reject incomplete or non-hexadecimal escapes anywhere in URLs."""
        for escape in ('%', '%0', '%ZZ', '%2G', '%%20'):
            for url in (f'{VALID_URL}&x={escape}', f'{VALID_URL}#{escape}'):
                with self.subTest(url=url):
                    with self.assertRaises(ValidationError):
                        normalize_youtube_url(url)

    def test_short_url_video_query(self):
        """Reject short URL video queries, including encoded names."""
        for query in (f'v={VIDEO_ID}', 'v=aaaaaaaaaaa', 'v=', 'v', '%76='):
            url = f'https://youtu.be/{VIDEO_ID}?{query}'
            with self.subTest(query=query):
                with self.assertRaises(ValidationError):
                    normalize_youtube_url(url)

    def test_valid_percent_escapes(self):
        """Preserve valid escapes and harmless short URL parameters."""
        urls = (
            f'{VALID_URL}&x=%20%2f%AF',
            f'https://youtu.be/{VIDEO_ID}?t=30&si=example#fragment',
        )
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(normalize_youtube_url(url), VALID_URL)
