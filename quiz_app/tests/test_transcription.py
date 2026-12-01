"""Whisper contracts using real local audio and no external operations."""

import builtins
import sys
import wave
from concurrent.futures import Future
from pathlib import Path
from pickle import UnpicklingError
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from types import ModuleType
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from quiz_app import utils


URL = 'https://www.youtube.com/watch?v=dQw4w9WgXcQ'
SECRET = 'secret-token private/path https://private.example'
TIMEOUT = 5
MODEL_ERRORS = (ImportError, OSError, RuntimeError, ValueError,
                EOFError, UnpicklingError)
INFERENCE_ERRORS = (OSError, RuntimeError, ValueError, EOFError)


def write_wav(path, frames=100):
    """Write genuine PCM frames without production fixture helpers."""
    with wave.open(str(path), 'wb') as audio:
        audio.setparams((1, 2, 16000, frames, 'NONE', 'uncompressed'))
        audio.writeframes(b'\x00\x00' * frames)


def local_download(url, directory):
    """Replace external downloading with real temporary WAV output."""
    path = Path(directory) / 'audio.wav'
    write_wav(path)
    return path


class ObservedLock:
    """Expose contention while retaining a real, bounded mutual exclusion."""

    def __init__(self):
        """Initialize an independent lock and acquisition counter."""
        self.lock = Lock()
        self.counter_lock = Lock()
        self.attempts = 0
        self.contended = Event()

    def __enter__(self):
        """Signal the second attempt before it can enter the operation."""
        with self.counter_lock:
            self.attempts += 1
            if self.attempts == 2:
                self.contended.set()
        if not self.lock.acquire(timeout=TIMEOUT):
            raise TimeoutError('Test lock acquisition timed out')
        return self

    def __exit__(self, *exc):
        """Always release the underlying lock, including on failure."""
        self.lock.release()


class TranscriptValidationTests(SimpleTestCase):
    """Check result shape and preserve meaningful transcript content."""

    def test_valid_text_is_stripped(self):
        """Remove surrounding spaces, tabs and newlines only."""
        self.assertEqual(utils.clean_transcript({'text': ' \tHello!\n'}),
                         'Hello!')

    def test_unicode_punctuation_and_internal_whitespace(self):
        """Keep multilingual text, punctuation and internal spacing."""
        text = 'سلام، دنیا!  Grüße\n日本語\t🙂?'
        self.assertEqual(utils.clean_transcript({'text': f'  {text}\n'}),
                         text)

    def test_invalid_transcript_results(self):
        """Reject absent, empty, non-string and non-dictionary results."""
        results = ({}, {'text': ''}, {'text': ' \t\r\n'},
                   *({'text': value} for value in (None, 1, False, [], {})),
                   None, [], (), 'text', 1, False)
        for result in results:
            with self.subTest(result=result):
                with self.assertRaises(utils.TranscriptionError) as caught:
                    utils.clean_transcript(result)
                self.assertEqual(str(caught.exception),
                                 'Invalid transcription result.')


class WhisperTestCase(SimpleTestCase):
    """Isolate the model cache, module import and real temporary storage."""

    def setUp(self):
        """Replace Whisper before any loader call and clear cached models."""
        utils._load_whisper_model.cache_clear()
        self.addCleanup(utils._load_whisper_model.cache_clear)
        self.whisper = ModuleType('whisper')
        self.whisper.load_model = Mock()
        self.model = self.whisper.load_model.return_value
        self.model.transcribe.return_value = {'text': '  Hello!\n'}
        self.enterContext(patch.dict(sys.modules, whisper=self.whisper))
        self.directory = self.enterContext(TemporaryDirectory())
        self.path = Path(self.directory) / 'audio.wav'
        write_wav(self.path)
        self.isolate_external_operations()

    def isolate_external_operations(self):
        """Block downloads and bound lock acquisition even on regressions."""
        self.enterContext(patch('quiz_app.utils.YoutubeDL'))
        for name in ('_whisper_model_lock', '_whisper_transcription_lock'):
            self.enterContext(patch.object(utils, name, ObservedLock()))

    def assert_safe_error(self, operation, message):
        """Require a public message with suppressed external diagnostics."""
        with self.assertRaises(utils.TranscriptionError) as caught:
            operation()
        self.assertEqual(str(caught.exception), message)
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertTrue(caught.exception.__suppress_context__)

    def start_worker(self, operation):
        """Capture thread failures and register bounded cleanup joins."""
        future = Future()
        def invoke():
            """Deliver either the operation result or its failure."""
            try:
                future.set_result(operation())
            except BaseException as error:
                future.set_exception(error)
        worker = Thread(target=invoke, daemon=True)
        self.addCleanup(self.finish_worker, worker)
        worker.start()
        return future

    def finish_worker(self, worker):
        """Release held operations and join before restoring resources."""
        if hasattr(self, 'release'):
            self.release.set()
        worker.join(TIMEOUT * 2)
        self.assertFalse(worker.is_alive(), 'Test worker did not terminate')

    def held_operation(self, *args, **kwargs):
        """Hold the first external operation until contention is observed."""
        self.entered.set()
        if not self.release.wait(TIMEOUT):
            raise TimeoutError('Test operation release timed out')
        return self.operation_result

    def begin_contention(self, lock_name, operation):
        """Start one held operation and a second caller at its lock."""
        self.entered, self.release = Event(), Event()
        self.addCleanup(self.release.set)
        lock = ObservedLock()
        self.enterContext(patch.object(utils, lock_name, lock))
        first = self.start_worker(operation)
        self.assertTrue(self.entered.wait(TIMEOUT))
        second = self.start_worker(operation)
        self.assertTrue(lock.contended.wait(TIMEOUT))
        return first, second


class TranscriptionAudioTests(WhisperTestCase):
    """Validate actual WAV inputs before touching the model."""

    def test_valid_path_and_string_inputs(self):
        """Accept both supported path representations without deletion."""
        for value in (self.path, str(self.path)):
            with self.subTest(value=value):
                self.assertEqual(utils.validate_transcription_path(value),
                                 self.path)
                self.assertEqual(utils.transcribe_audio(value), 'Hello!')
                self.assertTrue(self.path.is_file())

    def assert_invalid_audio(self, value):
        """Reject invalid audio without model loading or inference."""
        with self.assertRaises(utils.TranscriptionError) as caught:
            utils.transcribe_audio(value)
        self.assertEqual(str(caught.exception), 'Invalid audio file.')
        self.whisper.load_model.assert_not_called()
        self.model.transcribe.assert_not_called()

    def test_invalid_paths_and_types(self):
        """Reject missing files, directories, NUL paths and wrong types."""
        values = (self.path.with_name('missing.wav'), self.path.parent,
                  'invalid\x00.wav', None, 42, False, b'audio.wav', [])
        for value in values:
            with self.subTest(value=value):
                self.assert_invalid_audio(value)

    def test_empty_and_corrupt_files(self):
        """Reject zero bytes and data that is not a WAV container."""
        for content in (b'', b'not a wave'):
            with self.subTest(content=content):
                self.path.write_bytes(content)
                self.assert_invalid_audio(self.path)

    def test_zero_frame_wav(self):
        """Reject a valid WAV header without any PCM frames."""
        write_wav(self.path, frames=0)
        self.assert_invalid_audio(self.path)

    def test_truncated_wav(self):
        """Reject PCM data shorter than its header's declared length."""
        self.path.write_bytes(self.path.read_bytes()[:-2])
        self.assert_invalid_audio(self.path)


class WhisperModelTests(WhisperTestCase):
    """Verify lazy, cached, retryable and serialized model loading."""

    def test_base_cpu_model_is_reused(self):
        """Load exactly one multilingual base model on the CPU."""
        self.assertIs(utils.get_whisper_model(), self.model)
        self.assertIs(utils.get_whisper_model(), self.model)
        self.whisper.load_model.assert_called_once_with('base', device='cpu')

    def test_import_and_loading_are_lazy(self):
        """Validation neither imports Whisper nor loads its model."""
        with patch('builtins.__import__', wraps=builtins.__import__) as spy:
            utils.clean_transcript({'text': 'Hello'})
            utils.validate_transcription_path(self.path)
            self.assertFalse(any(call.args[0] == 'whisper'
                                 for call in spy.call_args_list))
            self.whisper.load_model.assert_not_called()
            utils.get_whisper_model()
            self.assertEqual(sum(call.args[0] == 'whisper'
                                 for call in spy.call_args_list), 1)
        self.whisper.load_model.assert_called_once()

    def test_import_failure_is_safe_and_retryable(self):
        """Missing Whisper produces a safe error without caching failure."""
        with patch.dict(sys.modules, whisper=None):
            self.assert_safe_error(utils.get_whisper_model,
                                   'Transcription model unavailable.')
        self.whisper.load_model.assert_not_called()
        self.assertIs(utils.get_whisper_model(), self.model)

    def test_loading_failures_are_safe_and_retryable(self):
        """Every expected loading failure permits a later successful load."""
        for error in MODEL_ERRORS:
            with self.subTest(error=error):
                utils._load_whisper_model.cache_clear()
                self.whisper.load_model.reset_mock()
                self.whisper.load_model.side_effect = [error(SECRET),
                                                       self.model]
                self.assert_safe_error(utils.get_whisper_model,
                                       'Transcription model unavailable.')
                self.assertIs(utils.get_whisper_model(), self.model)
                self.assertIs(utils.get_whisper_model(), self.model)
                self.assertEqual(self.whisper.load_model.call_count, 2)

    def test_unexpected_loader_error_propagates(self):
        """Do not disguise programming errors as unavailable models."""
        error = TypeError('programming failure')
        self.whisper.load_model.side_effect = error
        with self.assertRaises(TypeError) as caught:
            utils.get_whisper_model()
        self.assertIs(caught.exception, error)

    def test_concurrent_initial_calls_load_once(self):
        """Prove a second initial caller waits and shares the first model."""
        self.operation_result = self.model
        self.whisper.load_model.side_effect = self.held_operation
        try:
            first, second = self.begin_contention(
                '_whisper_model_lock', utils.get_whisper_model)
            self.assertEqual(self.whisper.load_model.call_count, 1)
        finally:
            self.release.set()
        self.assertIs(first.result(TIMEOUT), self.model)
        self.assertIs(second.result(TIMEOUT), self.model)
        self.whisper.load_model.assert_called_once_with('base', device='cpu')

    def test_loading_lock_released_after_failure(self):
        """A different thread can retry after a failed loading attempt."""
        self.whisper.load_model.side_effect = [RuntimeError(SECRET),
                                               self.model]
        self.assert_safe_error(utils.get_whisper_model,
                               'Transcription model unavailable.')
        future = self.start_worker(utils.get_whisper_model)
        self.assertIs(future.result(TIMEOUT), self.model)


class WhisperInferenceTests(WhisperTestCase):
    """Check transcription arguments, failures and shared-model locking."""

    def test_transcription_arguments_and_cleaned_result(self):
        """Send the actual path and language-preserving CPU arguments."""
        self.assertEqual(utils.transcribe_audio(self.path), 'Hello!')
        self.model.transcribe.assert_called_once_with(
            str(self.path), fp16=False, task='transcribe', language=None)
        self.whisper.load_model.assert_called_once_with('base', device='cpu')

    def test_expected_inference_failures_are_safe(self):
        """Sanitize every documented external inference exception."""
        for error in INFERENCE_ERRORS:
            with self.subTest(error=error):
                self.model.transcribe.side_effect = error(SECRET)
                self.assert_safe_error(
                    lambda: utils.transcribe_audio(self.path),
                    'Audio transcription failed.')

    def test_unexpected_programming_errors_propagate(self):
        """Preserve unexpected exception identity for debugging."""
        for error_type in (TypeError, AttributeError, KeyError):
            with self.subTest(error=error_type):
                error = error_type('programming failure')
                self.model.transcribe.side_effect = error
                with self.assertRaises(error_type) as caught:
                    utils.transcribe_audio(self.path)
                self.assertIs(caught.exception, error)

    def test_invalid_inference_result_is_rejected(self):
        """The public pipeline applies transcript validation to inference."""
        for result in ({}, {'text': '  '}, {'text': None}, []):
            with self.subTest(result=result):
                self.model.transcribe.return_value = result
                with self.assertRaisesMessage(utils.TranscriptionError,
                                              'Invalid transcription result.'):
                    utils.transcribe_audio(self.path)

    def test_concurrent_inference_is_serialized(self):
        """A contending caller cannot enter Whisper until the first exits."""
        self.operation_result = {'text': ' Hello! '}
        self.model.transcribe.side_effect = self.held_operation
        try:
            first, second = self.begin_contention(
                '_whisper_transcription_lock',
                lambda: utils.transcribe_audio(self.path))
            self.assertEqual(self.model.transcribe.call_count, 1)
        finally:
            self.release.set()
        self.assertEqual([first.result(TIMEOUT), second.result(TIMEOUT)],
                         ['Hello!', 'Hello!'])
        self.assertEqual(self.model.transcribe.call_count, 2)

    def test_inference_lock_released_after_failure(self):
        """Another thread can transcribe after each external failure."""
        for error in INFERENCE_ERRORS:
            with self.subTest(error=error):
                self.model.transcribe.side_effect = [error(SECRET),
                                                     {'text': 'Hello!'}]
                self.assert_safe_error(
                    lambda: utils.transcribe_audio(self.path),
                    'Audio transcription failed.')
                future = self.start_worker(
                    lambda: utils.transcribe_audio(self.path))
                self.assertEqual(future.result(TIMEOUT), 'Hello!')


class TranscriptionContextTests(WhisperTestCase):
    """Consume extracted audio inside its real temporary-file lifetime."""

    def available_during_inference(self, path, **kwargs):
        """Require usable PCM data throughout the model operation."""
        self.assertTrue(Path(path).is_file())
        with wave.open(path, 'rb') as audio:
            self.assertEqual(len(audio.readframes(100)), 200)
        return {'text': ' Hello! '}

    def test_successful_transcription_cleans_audio(self):
        """Keep extracted audio alive for inference, then remove storage."""
        self.model.transcribe.side_effect = self.available_during_inference
        with patch('quiz_app.utils.download_audio',
                   side_effect=local_download):
            with utils.extract_audio(URL) as path:
                self.assertEqual(utils.transcribe_audio(path), 'Hello!')
                self.assertTrue(path.is_file())
        self.model.transcribe.assert_called_once()
        self.assertFalse(path.exists())
        self.assertFalse(path.parent.exists())

    def failing_inference(self, path, **kwargs):
        """Inspect the live audio before simulating an inference failure."""
        self.available_during_inference(path, **kwargs)
        raise RuntimeError(SECRET)

    def test_failed_transcription_cleans_audio(self):
        """Remove extracted storage when the consumer cannot transcribe."""
        self.model.transcribe.side_effect = self.failing_inference
        with patch('quiz_app.utils.download_audio',
                   side_effect=local_download):
            with self.assertRaisesMessage(
                    utils.TranscriptionError, 'Audio transcription failed.'):
                with utils.extract_audio(URL) as path:
                    utils.transcribe_audio(path)
        self.model.transcribe.assert_called_once()
        self.assertFalse(path.exists())
        self.assertFalse(path.parent.exists())
