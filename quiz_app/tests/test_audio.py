"""Independent audio contracts with local WAV files and mocked downloads."""

import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase
from yt_dlp.utils import DownloadError, PostProcessingError

from quiz_app.utils import (
    AudioExtractionError, build_audio_options, download_audio, extract_audio,
    validate_audio_file,
)


URL = 'https://www.youtube.com/watch?v=dQw4w9WgXcQ'
SECRET = 'secret-token private/path https://private.example'


def write_wav(path, frames=100):
    """Produce real PCM audio independently of production validation."""
    with wave.open(str(path), 'wb') as audio:
        audio.setparams((1, 2, 16000, frames, 'NONE', 'uncompressed'))
        audio.writeframes(b'\x00\x00' * frames)


class AudioTests(SimpleTestCase):
    """Verify isolation, failure boundaries and cleanup without networking."""

    def setUp(self):
        """Mock only yt-dlp while retaining real temporary storage."""
        self.factory = self.enterContext(patch('quiz_app.utils.YoutubeDL'))
        self.downloader = self.factory.return_value.__enter__.return_value
        self.downloader.download.side_effect = self.create_download
        self.directories = []

    def create_download(self, urls):
        """Simulate the converted output at yt-dlp's configured location."""
        options = self.factory.call_args.args[0]
        path = Path(options['outtmpl'].replace('%(ext)s', 'wav'))
        self.directories.append(path.parent)
        write_wav(path)
        return 0

    def assert_cleaned(self):
        """Require every observed download directory to be removed."""
        self.assertTrue(self.directories)
        for directory in self.directories:
            self.assertFalse(directory.exists())

    def test_success_and_normalization(self):
        """Normalize short URLs and keep audio alive only during use."""
        with extract_audio('https://youtu.be/dQw4w9WgXcQ?t=3') as path:
            self.assertTrue(path.is_file())
            validate_audio_file(path)
            self.downloader.download.assert_called_once_with([URL])
        self.assertFalse(path.exists())
        self.assert_cleaned()

    def test_playlist_parameters_removed(self):
        """A watch URL with playlist context downloads only its video."""
        with extract_audio(URL + '&list=private&index=2'):
            self.downloader.download.assert_called_once_with([URL])
            self.assertTrue(self.factory.call_args.args[0]['noplaylist'])

    def test_invalid_urls(self):
        """Reject invalid inputs before storage allocation or networking."""
        urls = (None, '', 'http://youtu.be/dQw4w9WgXcQ',
                'https://example.com', 'https://youtube.com/playlist?list=x')
        with patch('quiz_app.utils.TemporaryDirectory') as temporary:
            for url in urls:
                with self.subTest(url=url), self.assertRaises(ValidationError):
                    with extract_audio(url):
                        self.fail('Invalid URL yielded audio')
            temporary.assert_not_called()
        self.factory.assert_not_called()

    def test_download_options(self):
        """Require WAV, Node, bounded retries and serial fragment fetching."""
        options = build_audio_options(Path('temporary'))
        self.assertEqual(options['format'], 'bestaudio/best')
        self.assertEqual(options['js_runtimes'], {'node': {}})
        self.assertEqual(options['postprocessors'], [{
            'key': 'FFmpegExtractAudio', 'preferredcodec': 'wav'}])
        self.assertEqual(options['outtmpl'],
                         str(Path('temporary') / 'audio.%(ext)s'))
        self.assertEqual(options['concurrent_fragment_downloads'], 1)
        for key in ('retries', 'fragment_retries', 'extractor_retries',
                    'file_access_retries', 'socket_timeout'):
            self.assertGreater(options[key], 0)
            self.assertLessEqual(options[key], 30)

    def failing_download(self, urls):
        """Leave partial data before a simulated external failure."""
        self.create_download(urls)
        raise self.failure

    def test_external_failures(self):
        """Hide network, FFmpeg and disk diagnostics and remove partials."""
        for error in (DownloadError, PostProcessingError, OSError):
            self.failure = error(SECRET)
            self.downloader.download.side_effect = self.failing_download
            with self.subTest(error=error):
                with self.assertRaises(AudioExtractionError) as caught:
                    with extract_audio(URL):
                        self.fail('Failed download yielded audio')
                self.assertEqual(str(caught.exception),
                                 'Audio extraction failed.')
                self.assertTrue(caught.exception.__suppress_context__)
                self.assert_cleaned()

    def test_nonzero_download_status(self):
        """Reject downloader failure status even without an exception."""
        self.downloader.download.side_effect = None
        self.downloader.download.return_value = 1
        with TemporaryDirectory() as directory:
            with self.assertRaises(AudioExtractionError):
                download_audio(URL, directory)

    def test_invalid_audio(self):
        """Reject missing, empty, corrupt, zero-frame and truncated WAVs."""
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'audio.wav'
            for content in (None, b'', b'not a wave'):
                if content is not None:
                    path.write_bytes(content)
                with self.assertRaises(AudioExtractionError):
                    validate_audio_file(path)

    def test_empty_and_truncated_frames(self):
        """Reject valid WAV headers with absent or incomplete PCM data."""
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'audio.wav'
            write_wav(path, frames=0)
            with self.assertRaises(AudioExtractionError):
                validate_audio_file(path)
            write_wav(path)
            path.write_bytes(path.read_bytes()[:-2])
            with self.assertRaises(AudioExtractionError):
                validate_audio_file(path)

    def test_validation_failure_cleanup(self):
        """Remove storage when conversion produces corrupt audio."""
        def corrupt_download(urls):
            """Replace a simulated download with invalid bytes."""
            self.create_download(urls)
            (self.directories[-1] / 'audio.wav').write_bytes(b'broken')
            return 0
        self.downloader.download.side_effect = corrupt_download
        with self.assertRaises(AudioExtractionError):
            with extract_audio(URL):
                self.fail('Corrupt audio yielded')
        self.assert_cleaned()

    def test_consumer_exception_cleanup(self):
        """Preserve the consumer's exception and still remove audio."""
        error = OSError('consumer failure')
        with self.assertRaises(OSError) as caught:
            with extract_audio(URL):
                raise error
        self.assertIs(caught.exception, error)
        self.assert_cleaned()

    def test_temporary_creation_failure(self):
        """Sanitize filesystem failures before download begins."""
        with patch('quiz_app.utils.TemporaryDirectory',
                   side_effect=OSError(SECRET)):
            with self.assertRaisesMessage(AudioExtractionError,
                                          'Audio extraction failed.'):
                with extract_audio(URL):
                    self.fail('Storage failure yielded')
        self.factory.assert_not_called()

    def test_missing_conversion_output_cleanup(self):
        """Remove the directory if a downloader leaves no WAV output."""
        def missing_download(urls):
            """Simulate a successful status without converted output."""
            self.create_download(urls)
            (self.directories[-1] / 'audio.wav').unlink()
            return 0
        self.downloader.download.side_effect = missing_download
        with self.assertRaises(AudioExtractionError):
            with extract_audio(URL):
                self.fail('Missing audio yielded')
        self.assert_cleaned()

    def test_cleanup_failure_is_safe(self):
        """Hide filesystem details when temporary removal fails."""
        with TemporaryDirectory() as directory:
            with patch('quiz_app.utils.TemporaryDirectory') as factory:
                factory.return_value.name = directory
                factory.return_value.cleanup.side_effect = OSError(SECRET)
                with self.assertRaisesMessage(AudioExtractionError,
                                              'Audio extraction failed.'):
                    with extract_audio(URL):
                        pass

    def test_downloader_initialization_failure(self):
        """Sanitize errors raised before the downloader context opens."""
        self.factory.side_effect = OSError(SECRET)
        with TemporaryDirectory() as directory:
            with self.assertRaisesMessage(AudioExtractionError,
                                          'Audio extraction failed.'):
                download_audio(URL, directory)

    def test_downloader_logs_are_suppressed(self):
        """External diagnostics cannot reach stderr through the logger."""
        logger = build_audio_options('temporary')['logger']
        with patch('sys.stderr') as stderr:
            for method in (logger.debug, logger.warning, logger.error):
                method(SECRET)
        stderr.write.assert_not_called()

    def test_concurrent_directory_isolation(self):
        """Simultaneous consumers receive separate live directories."""
        barrier = Barrier(2)
        def consume(url):
            """Hold both real directories open before checking isolation."""
            with extract_audio(url) as path:
                barrier.wait(timeout=10)
                self.assertTrue(path.exists())
                return path
        with patch('quiz_app.utils.download_audio', side_effect=local_audio):
            with ThreadPoolExecutor(max_workers=2) as executor:
                paths = list(executor.map(consume, [URL, URL]))
        self.assertNotEqual(paths[0].parent, paths[1].parent)
        self.assertTrue(all(not path.parent.exists() for path in paths))


def local_audio(url, directory):
    """Write mock output directly into each concurrent caller's storage."""
    path = Path(directory) / 'audio.wav'
    write_wav(path)
    return path
