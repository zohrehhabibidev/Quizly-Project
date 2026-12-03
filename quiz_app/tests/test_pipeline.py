"""Offline Card 25 orchestration, real SQL and transaction contracts.

No suite has been executed as part of implementation. Provider entry points
are replaced before requests. Real temporary WAVs, parsing and SQL remain.
Rendering, disconnects, ambiguous commits and process death are outside the
pre-commit serializer contract; they need separate environment verification.
"""

import json
import wave
from copy import deepcopy
from functools import wraps
from pathlib import Path
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection
from django.test import override_settings
from google.genai import types
from rest_framework.test import APITransactionTestCase
from yt_dlp.utils import DownloadError, PostProcessingError

from auth_app.tests.helpers import AuthFixtures, client_with, make_user, post
from auth_app.utils import generate_tokens
from quiz_app import services, utils
from quiz_app.models import Question, Quiz
from quiz_app.serializers import QuizSerializer


URL = 'https://www.youtube.com/watch?v=dQw4w9WgXcQ'
SHORT_URL = 'https://youtu.be/dQw4w9WgXcQ?t=30'
SECRET = 'private credential transcript C:/private/audio.wav secret-9271'
FAILURE = {'detail': 'Quiz generation failed.'}


class CallbackAssertionError(BaseException):
    """Escape production Exception handlers when a test callback is wrong."""


def guard_callback(callback):
    """Keep callback assertions from masquerading as injected failures."""
    @wraps(callback)
    def guarded(*args, **kwargs):
        """Propagate test assertion failures beyond the HTTP error boundary."""
        try:
            return callback(*args, **kwargs)
        except AssertionError as error:
            args[0].callback_errors.append((callback.__name__, str(error)))
            raise CallbackAssertionError(str(error)) from error
    return guarded


def content_fixture():
    """Define counts and values independently of production constants."""
    return {
        'title': 'زبان‌ها — Sprachen', 'description': '日本語\nLanguage facts.',
        'questions': [
            {'question_title': f'پرسش {number} — Frage?',
             'question_options': ['Python', '日本語', 'Deutsch', 'العربية'],
             'answer': '日本語'} for number in range(10)
        ],
    }


def sdk_response(content):
    """Exercise the real parser with a genuine SDK response model."""
    return types.GenerateContentResponse(candidates=[types.Candidate(
        finish_reason='STOP', content=types.Content(parts=[types.Part(
            text=json.dumps(content, ensure_ascii=False))]))])


class PipelineCase(AuthFixtures, APITransactionTestCase):
    """Use actual autocommit boundaries, isolated JWTs and provider doubles."""

    def setUp(self):
        """Install all provider guards before creating independent fixtures."""
        super().setUp()
        self.enterContext(override_settings(
            ROOT_URLCONF='core.urls', GEMINI_API_KEY='fake-key',
            GEMINI_MODEL='fake-model'))
        self.content = content_fixture()
        self.paths, self.events, self.callback_errors = [], [], []
        self.install_providers()
        self.install_validation_probe()
        self.seed = services.persist_quiz(self.user, URL, self.content)
        self.before = self.snapshot()

    def install_providers(self):
        """Replace network and inference entry points, never persistence."""
        self.downloader = self.enterContext(patch('quiz_app.utils.YoutubeDL'))
        self.download = self.downloader.return_value.__enter__.return_value
        self.download.download.side_effect = self.write_download
        self.transcribe = self.enterContext(patch(
            'quiz_app.services.transcribe_audio', side_effect=self.transcript))
        self.enterContext(patch(
            'quiz_app.utils.get_whisper_model', side_effect=
            CallbackAssertionError('Live Whisper')))
        self.factory = self.enterContext(patch('quiz_app.utils.genai.Client'))
        self.remote = self.factory.return_value.__enter__.return_value
        self.remote.models.generate_content.side_effect = self.generated

    def install_validation_probe(self):
        """Keep real validation and assert it happens before transactions."""
        self.validator = utils.validate_generated_quiz
        self.validation = self.enterContext(patch(
            'quiz_app.utils.validate_generated_quiz',
            side_effect=self.validate_content))

    @guard_callback
    def validate_content(self, data):
        """Observe transaction state without replacing validation rules."""
        self.assertFalse(connection.in_atomic_block)
        return self.validator(data)

    def snapshot(self):
        """Include existing rows and authentication state in every rollback."""
        return (*super().snapshot(),
                list(Quiz.objects.order_by('id').values()),
                list(Question.objects.order_by('id').values()))

    @guard_callback
    def write_download(self, urls):
        """Write real WAV data and check the external transaction state."""
        self.assertFalse(connection.in_atomic_block)
        self.assertEqual(urls, [URL])
        self.events.append('download')
        options = self.downloader.call_args.args[0]
        path = Path(options['outtmpl'].replace('%(ext)s', 'wav'))
        self.paths.append(path)
        with wave.open(str(path), 'wb') as audio:
            audio.setparams((1, 2, 16000, 100, 'NONE', 'uncompressed'))
            audio.writeframes(b'\x00\x00' * 100)
        return 0

    @guard_callback
    def transcript(self, path):
        """Require live audio and autocommit throughout external inference."""
        self.assertFalse(connection.in_atomic_block)
        self.assertTrue(path.is_file())
        self.events.append('transcribe')
        return 'Independent multilingual transcript.'

    @guard_callback
    def generated(self, **kwargs):
        """Return SDK data only after audio cleanup, outside transactions."""
        self.assertFalse(connection.in_atomic_block)
        self.assert_cleaned()
        self.events.append('gemini')
        return sdk_response(self.content)

    def send(self, payload=None):
        """Exercise production middleware, authentication and JSON parsing."""
        try:
            return post(self.client, 'quizzes', payload or {'url': URL})
        finally:
            self.assertEqual(self.callback_errors, [])

    def assert_cleaned(self):
        """Check every observed directory after normal cleanup."""
        self.assertTrue(self.paths)
        for path in self.paths:
            self.assertFalse(path.exists())
            self.assertFalse(path.parent.exists())

    def assert_failure(self, response):
        """Require exact safe JSON and complete rollback of actual SQL."""
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json(), FAILURE)
        self.assertEqual(response['Content-Type'].split(';')[0],
                         'application/json')
        for private in (SECRET, 'Traceback', 'RuntimeError', 'DatabaseError'):
            self.assertNotContains(response, private, status_code=500)
        self.assertEqual(self.snapshot(), self.before)
        self.assert_no_cookies(response)
        self.assertFalse(connection.in_atomic_block)
        self.assertFalse(connection.needs_rollback)

    def stamp(self, value):
        """Independently format the existing UTC response contract."""
        return value.isoformat().replace('+00:00', 'Z')

    def expected_question(self, question):
        """Specify every POST question field independently of serializers."""
        return {
            'id': question.pk, 'question_title': question.question_title,
            'question_options': question.question_options,
            'answer': question.answer,
            'created_at': self.stamp(question.created_at),
            'updated_at': self.stamp(question.updated_at),
        }

    def expected_quiz(self, quiz):
        """Specify all POST quiz fields, including ordered question times."""
        return {
            'id': quiz.pk, 'title': quiz.title,
            'description': quiz.description, 'video_url': quiz.video_url,
            'created_at': self.stamp(quiz.created_at),
            'updated_at': self.stamp(quiz.updated_at),
            'questions': [self.expected_question(q)
                          for q in quiz.questions.order_by('id')],
        }

    def assert_success(self, response):
        """Check exact response, ownership, real rows and provider sequence."""
        self.assertEqual(response.status_code, 201)
        quiz = Quiz.objects.exclude(pk=self.seed.pk).get()
        self.assertEqual(quiz.owner_id, self.user.pk)
        self.assertEqual(response.json(), self.expected_quiz(quiz))
        self.assertEqual(Quiz.objects.count(), 2)
        self.assertEqual(Question.objects.count(), 20)
        self.assertEqual(self.events, ['download', 'transcribe', 'gemini'])
        self.validation.assert_called()
        self.assert_public_values(response.json())
        self.assert_generated_questions(response.json()['questions'])
        self.assert_cleaned()
        return quiz

    def assert_public_values(self, data):
        """Compare generated root text and preserve all pre-existing rows."""
        self.assertEqual(data['title'], self.content['title'])
        self.assertEqual(data['description'], self.content['description'])
        self.assertEqual(list(Quiz.objects.filter(pk=self.seed.pk).values()),
                         self.before[-2])
        self.assertEqual(list(Question.objects.filter(
            quiz=self.seed).order_by('id').values()), self.before[-1])
        self.assertEqual(super().snapshot(), self.before[:-2])

    def assert_generated_questions(self, questions):
        """Pin ten ordered questions, four distinct options and an answer."""
        self.assertEqual(len(questions), 10)
        for actual, expected in zip(questions, self.content['questions']):
            for field in ('question_title', 'question_options', 'answer'):
                self.assertEqual(actual[field], expected[field])
            self.assertEqual(len(actual['question_options']), 4)
            self.assertEqual(len(set(actual['question_options'])), 4)
            self.assertEqual(
                actual['question_options'].count(actual['answer']), 1)


class PipelineSuccessTests(PipelineCase):
    """Actual orchestration with SDK parsing, ordered SQL and HTTP output."""

    def test_canonical_multilingual_success(self):
        """Retain multilingual values, schema and authenticated ownership."""
        self.assert_success(self.send())

    def test_short_url_and_foreign_owner_injection(self):
        """Persist canonical URLs and ignore submitted foreign ownership."""
        other = make_user('foreign-injection')
        self.before = self.snapshot()
        quiz = self.assert_success(self.send(
            {'url': SHORT_URL, 'owner': other.pk}))
        self.assertEqual(quiz.video_url, URL)
        self.assertFalse(Quiz.objects.filter(owner=other).exists())

    def test_direct_preparation_rejects_invalid_url(self):
        """Reject direct service input before storage or provider work."""
        with patch('quiz_app.utils.TemporaryDirectory') as temporary:
            with self.assertRaises(ValidationError):
                services.prepare_quiz('https://private.example/video')
        temporary.assert_not_called()
        self.downloader.assert_not_called()
        self.transcribe.assert_not_called()
        self.factory.assert_not_called()
        self.assertEqual(self.snapshot(), self.before)

    def test_model_returning_service_contract(self):
        """Direct callers receive a persisted model with ten questions."""
        quiz = services.generate_quiz(self.user, SHORT_URL)
        self.assertIsInstance(quiz, Quiz)
        self.assertEqual(quiz.video_url, URL)
        self.assertEqual(quiz.owner_id, self.user.pk)
        self.assertEqual(quiz.questions.count(), 10)
        self.assert_cleaned()

    def test_subsequent_reads_and_foreign_access(self):
        """GET keeps compact question fields and enforces owner isolation."""
        quiz = self.assert_success(self.send())
        path = f'/api/quizzes/{quiz.pk}/'
        detail = self.client.get(path)
        self.assertEqual(detail.status_code, 200)
        self.assert_read_data(detail.json(), quiz)
        listing = self.client.get('/api/quizzes/')
        self.assertEqual(listing.status_code, 200)
        self.assertEqual({q['id'] for q in listing.json()},
                         {self.seed.pk, quiz.pk})
        foreign = client_with(generate_tokens(make_user('foreign-reader')))
        self.assertEqual(foreign.get(path).status_code, 403)
        self.assertEqual(foreign.get('/api/quizzes/').json(), [])

    def assert_read_data(self, data, quiz):
        """Keep the established GET schema distinct from POST timestamps."""
        expected = deepcopy(self.expected_quiz(quiz))
        for question in expected['questions']:
            del question['created_at']
            del question['updated_at']
        self.assertEqual(data, expected)

    def test_serialization_select_inside_transaction(self):
        """Observe the actual ordered Question SELECT before commit."""
        self.selects = []
        with connection.execute_wrapper(self.observe_select):
            self.assert_success(self.send())
        self.assertEqual(self.selects, [True])

    @guard_callback
    def observe_select(self, execute, sql, params, many, context):
        """Observe only POST serialization, excluding assertion-time reads."""
        if self.is_question_select(sql) and connection.in_atomic_block:
            self.assertIn('ORDER BY', sql)
            self.selects.append(True)
        return execute(sql, params, many, context)

    def is_question_select(self, sql):
        """Recognize real Question reads without patching ORM behavior."""
        return sql.lstrip().upper().startswith('SELECT') and (
            '"quiz_app_question"' in sql)


class PipelineFailureTests(PipelineCase):
    """Expected and unexpected failures must stop work and hide diagnostics."""

    def test_extraction_failure_short_circuits(self):
        """Downloader failure prevents inference, Gemini and writes."""
        for error in (OSError, DownloadError, PostProcessingError):
            with self.subTest(error=error):
                self.download.download.reset_mock()
                self.download.download.side_effect = error(SECRET)
                self.assert_failure(self.send())
                self.download.download.assert_called_once_with([URL])
                self.transcribe.assert_not_called()
                self.factory.assert_not_called()

    def test_transcription_failure_cleans_audio(self):
        """Inference failure cleans real audio and prevents Gemini."""
        self.transcribe.side_effect = utils.TranscriptionError(SECRET)
        self.assert_failure(self.send())
        self.assert_cleaned()
        self.transcribe.assert_called_once()
        self.factory.assert_not_called()

    def test_gemini_failure_after_audio_cleanup(self):
        """Generation failure has no writes and closes the SDK client."""
        self.remote.models.generate_content.side_effect = (
            utils.GeminiIntegrationError(SECRET))
        self.assert_failure(self.send())
        self.assert_cleaned()
        self.remote.models.generate_content.assert_called_once()
        self.factory.return_value.__exit__.assert_called_once()

    def test_real_generated_validation_failure(self):
        """Real SDK response parsing rejects invalid answer membership."""
        self.content['questions'][0]['answer'] = SECRET
        self.assert_failure(self.send())
        self.validation.assert_called_once_with(self.content)
        self.assert_cleaned()
        self.remote.models.generate_content.assert_called_once()
        self.factory.return_value.__exit__.assert_called_once()

    @guard_callback
    def cleanup_then_fail(self, temporary):
        """Check autocommit, remove files, then inject cleanup failure."""
        self.assertFalse(connection.in_atomic_block)
        self.original_cleanup(temporary)
        self.cleanup_calls += 1
        raise OSError(SECRET)

    def check_cleanup_failure(self, inference_failure=False):
        """Inject deterministic cleanup failure without leaving test files."""
        self.cleanup_calls = 0
        self.original_cleanup = utils.TemporaryDirectory.cleanup
        if inference_failure:
            self.transcribe.side_effect = utils.TranscriptionError(SECRET)
        with patch.object(utils.TemporaryDirectory, 'cleanup', autospec=True,
                          side_effect=self.cleanup_then_fail):
            self.assert_failure(self.send())
        self.assertEqual(self.cleanup_calls, 1)
        self.assert_cleaned()
        self.factory.assert_not_called()

    def test_cleanup_failure_prevents_generation(self):
        """Even successful transcription cannot bypass failed cleanup."""
        self.check_cleanup_failure()

    def test_cleanup_failure_during_transcription_failure(self):
        """Replacement cleanup errors remain safe and cannot cause writes."""
        self.check_cleanup_failure(inference_failure=True)

    def test_gemini_cleanup_failure_prevents_persistence(self):
        """A valid response is discarded if client cleanup fails."""
        self.factory.return_value.__exit__.side_effect = OSError(SECRET)
        self.assert_failure(self.send())
        self.assert_cleaned()
        self.validation.assert_called_once_with(self.content)
        self.factory.return_value.__exit__.assert_called_once()

    def test_unexpected_provider_errors_with_debug(self):
        """Unexpected errors at every provider boundary stay generic."""
        for target in (self.download.download, self.transcribe,
                       self.remote.models.generate_content):
            original = target.side_effect
            for debug in (False, True):
                with self.subTest(target=target, debug=debug):
                    with override_settings(DEBUG=debug):
                        target.reset_mock()
                        target.side_effect = RuntimeError(SECRET)
                        self.assert_failure(self.send())
                        target.assert_called_once()
            target.side_effect = original

    def test_safe_operation_log(self):
        """Log a fixed event without exception text or traceback context."""
        self.transcribe.side_effect = RuntimeError(SECRET)
        with self.assertLogs('quiz_app.views', level='ERROR') as captured:
            self.assert_failure(self.send())
        self.transcribe.assert_called_once()
        self.assertEqual(captured.output,
                         ['ERROR:quiz_app.views:Quiz creation failed.'])
        self.assertIsNone(captured.records[0].exc_info)


class PipelineRollbackTests(PipelineCase):
    """Fault injection retains real SQL and Django rollback machinery."""

    def test_quiz_insert_failure(self):
        """A real INSERT execution error leaves no aggregate behind."""
        self.insert_target, self.fail_at, self.insert_count = 'quiz', 1, 0
        with connection.execute_wrapper(self.fail_insert):
            response = self.send()
        self.assertEqual(self.insert_count, 1)
        self.assert_failure(response)

    @guard_callback
    def fail_insert(self, execute, sql, params, many, context):
        """Fail selected SQL execution, leaving transaction handling real."""
        table = f'INSERT INTO "quiz_app_{self.insert_target}"'
        if table in sql:
            self.assertTrue(connection.in_atomic_block)
            self.insert_count += 1
            if self.insert_count == self.fail_at:
                raise DatabaseError(SECRET)
        return execute(sql, params, many, context)

    def test_first_middle_final_question_insert_failures(self):
        """Every failure position rolls back Quiz and earlier Questions."""
        for number in (1, 5, 10):
            with self.subTest(question=number):
                self.insert_target = 'question'
                self.fail_at, self.insert_count = number, 0
                with connection.execute_wrapper(self.fail_insert):
                    response = self.send()
                self.assertEqual(self.insert_count, number)
                self.assert_failure(response)

    @guard_callback
    def save_then_fail(self, instance, *args, **kwargs):
        """Execute real save SQL and prove the row exists before failure."""
        self.original_save(instance, *args, **kwargs)
        self.assertTrue(type(instance).objects.filter(pk=instance.pk).exists())
        self.writes += 1
        if self.writes == self.fail_at:
            raise RuntimeError(SECRET)

    def check_write_rollback(self, model, number):
        """Inject after actual save, preserving all existing aggregate rows."""
        self.original_save = model.save
        self.writes, self.fail_at = 0, number
        with patch.object(model, 'save', autospec=True,
                          side_effect=self.save_then_fail):
            response = self.send()
        self.assertEqual(self.writes, number)
        self.assert_failure(response)

    def test_quiz_write_then_unexpected_failure(self):
        """A completed Quiz insert is rolled back on unexpected failure."""
        for debug in (False, True):
            with self.subTest(debug=debug), override_settings(DEBUG=debug):
                self.check_write_rollback(Quiz, 1)

    def test_question_write_then_unexpected_failure(self):
        """Completed middle and final inserts cannot leave partial quizzes."""
        for number in (5, 10):
            with self.subTest(question=number):
                self.check_write_rollback(Question, number)

    @guard_callback
    def fail_question_select(self, execute, sql, params, many, context):
        """Fail the real serialization SELECT after verifying all inserts."""
        if 'INSERT INTO "quiz_app_question"' in sql:
            self.question_inserts += 1
        if (sql.lstrip().upper().startswith('SELECT')
                and '"quiz_app_question"' in sql):
            self.assertTrue(connection.in_atomic_block)
            self.assertEqual(Quiz.objects.count(), 2)
            self.assertEqual(self.question_inserts, 10)
            self.select_failed = True
            raise DatabaseError(SECRET)
        return execute(sql, params, many, context)

    def test_actual_serialization_select_failure(self):
        """Question query failure rolls back the newly inserted aggregate."""
        self.select_failed, self.question_inserts = False, 0
        with connection.execute_wrapper(self.fail_question_select):
            response = self.send()
        self.assertTrue(self.select_failed)
        self.assert_failure(response)

    @guard_callback
    def representation_failure(self, serializer, instance):
        """Prove all inserts exist before an unexpected serializer error."""
        self.assertTrue(connection.in_atomic_block)
        self.assertEqual(instance.questions.count(), 10)
        self.assertEqual(Question.objects.count(), 20)
        self.represented = True
        raise RuntimeError(SECRET)

    def test_representation_failure_under_both_debug_settings(self):
        """Unexpected representation errors roll back with safe JSON."""
        for debug in (False, True):
            with self.subTest(debug=debug), override_settings(DEBUG=debug):
                self.represented = False
                with patch.object(QuizSerializer, 'to_representation',
                                  autospec=True,
                                  side_effect=self.representation_failure):
                    self.assert_failure(self.send())
                self.assertTrue(self.represented)

    def test_definite_commit_failure_and_connection_recovery(self):
        """Fail before commit, then exercise real rollback and retry."""
        with patch.object(connection, '_commit',
                          side_effect=DatabaseError(SECRET)) as commit:
            response = self.send()
        commit.assert_called_once()
        self.assert_failure(response)
        self.events.clear()
        self.assert_success(self.send())
