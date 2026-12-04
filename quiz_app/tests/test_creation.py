"""HTTP creation contracts using real JWTs and local service doubles."""

import json
from contextlib import contextmanager
from unittest.mock import patch

from django.test import override_settings

from auth_app.tests.helpers import (
    AuthTestCase, NOW, client_with, make_user, post, signed_claim,
)
from quiz_app.models import Question, Quiz
from quiz_app.utils import GeminiIntegrationError


URL = 'https://www.youtube.com/watch?v=dQw4w9WgXcQ'
SHORT_URL = 'https://youtu.be/dQw4w9WgXcQ'
SERVICE = 'quiz_app.views.create_quiz_data'
SECRET = 'private Gemini credential: test-secret-value'


class QuizCreationTests(AuthTestCase):
    """Exercise middleware, parsing, authentication and persisted responses."""

    def setUp(self):
        """Reuse isolated JWT fixtures while restoring production routing."""
        super().setUp()
        self.enterContext(override_settings(ROOT_URLCONF='core.urls'))

    def snapshot(self):
        """Include full quiz and question rows in authentication snapshots."""
        return (*super().snapshot(), list(Quiz.objects.values()),
                list(Question.objects.values()))

    def assert_blocked(self, send, status, field='detail'):
        """Require rejected HTTP requests to skip generation and all writes."""
        before = self.snapshot()
        with patch(SERVICE) as service:
            response = send()
        self.assertEqual(response.status_code, status)
        self.assertIn(field, response.json())
        self.assertTrue(response.json()[field])
        service.assert_not_called()
        self.assertEqual(self.snapshot(), before)
        self.assert_no_cookies(response)
        return response

    def raw_post(self, body):
        """Send exact JSON through the production parser and middleware."""
        return self.client.post(
            '/api/quizzes/', body, content_type='application/json',
            HTTP_ORIGIN='https://frontend.example',
        )

    def test_missing_authentication(self):
        """A trusted origin cannot replace the required access cookie."""
        response = self.assert_blocked(
            lambda: post(client_with(), 'quizzes', {'url': URL}), 401,
        )
        self.assertTrue(response['WWW-Authenticate'].startswith('Bearer'))

    def test_invalid_access_cookie(self):
        """Reject malformed JWTs without calling the generation service."""
        client = client_with({'access': 'broken.signature.token'})
        self.assert_blocked(
            lambda: post(client, 'quizzes', {'url': URL}), 401,
        )

    def test_expired_access_cookie(self):
        """Reject a genuinely signed token whose expiry is in the past."""
        raw = signed_claim(self.tokens, 'access', 'exp',
                           int(NOW.timestamp()) - 1)
        client = client_with({'access': raw})
        self.assert_blocked(
            lambda: post(client, 'quizzes', {'url': URL}), 401,
        )

    def test_untrusted_origin(self):
        """Origin middleware rejects even an authenticated valid request."""
        self.assert_blocked(lambda: post(
            self.client, 'quizzes', {'url': URL},
            HTTP_ORIGIN='https://untrusted.example',
        ), 403)

    def test_missing_url(self):
        """Require a URL field before invoking generation."""
        self.assert_blocked(
            lambda: post(self.client, 'quizzes', {}), 400, 'url',
        )

    def test_invalid_url(self):
        """Reject unsupported URLs and malformed YouTube identifiers."""
        values = ('', ' ', 'not a URL', 'https://example.com/video',
                  'https://youtube.com/watch?v=invalid',
                  URL + '&v=aaaaaaaaaaa', 'http://youtu.be/dQw4w9WgXcQ')
        for value in values:
            with self.subTest(url=value):
                self.assert_blocked(lambda: post(
                    self.client, 'quizzes', {'url': value},
                ), 400, 'url')

    def test_incorrect_url_types(self):
        """Reject JSON values that cannot represent a URL string."""
        for value in (None, True, False, 123, 1.5, [], {}, [URL]):
            with self.subTest(value=value):
                self.assert_blocked(lambda: post(
                    self.client, 'quizzes', {'url': value},
                ), 400, 'url')

    def test_malformed_json(self):
        """Parser failures return 400 before generation or persistence."""
        for body in ('{"url":', '{invalid}', '{"url": "x",}'):
            with self.subTest(body=body):
                self.assert_blocked(lambda: self.raw_post(body), 400)

    def test_non_object_bodies(self):
        """Reject valid JSON arrays, scalars and null at the HTTP boundary."""
        for value in ([], [URL], 'text', 123, True, None):
            with self.subTest(value=value):
                self.assert_blocked(
                    lambda: self.raw_post(json.dumps(value)),
                    400, 'non_field_errors',
                )

    def test_expected_generation_failure(self):
        """An expected service failure is mocked and never calls providers."""
        self.assert_service_failure(GeminiIntegrationError(SECRET))

    def assert_service_failure(self, error):
        """Keep exact safe JSON, snapshot, call and cookie assertions."""
        before = self.snapshot()
        with patch(SERVICE, side_effect=error) as service:
            response = post(self.client, 'quizzes', {'url': URL})
        self.assertEqual(response.status_code, 500)
        service.assert_called_once_with(self.user, URL)
        self.assertEqual(response.json(),
                         {'detail': 'Quiz generation failed.'})
        self.assertEqual(response['Content-Type'], 'application/json')
        for private in (SECRET, 'Traceback', type(error).__name__):
            self.assertNotContains(response, private, status_code=500)
        self.assertEqual(self.snapshot(), before)
        self.assert_no_cookies(response)

    def generate_locally(self, owner, video_url, content):
        """Persist deterministic mock output without any external AI calls."""
        quiz = Quiz.objects.create(owner=owner, video_url=video_url,
                                   title='Local quiz', description='Fixture')
        for number in range(10):
            options = [f'Option {number}-{index}' for index in range(4)]
            Question.objects.create(
                quiz=quiz, question_title=f'Question {number}',
                question_options=options, answer=options[0],
            )
        return quiz

    def expected_question(self, question):
        """Build an independent full response contract from persisted rows."""
        return {
            'id': question.pk, 'question_title': question.question_title,
            'question_options': question.question_options,
            'answer': question.answer,
            'created_at': question.created_at.isoformat().replace(
                '+00:00', 'Z'),
            'updated_at': question.updated_at.isoformat().replace(
                '+00:00', 'Z'),
        }

    def expected_quiz(self, quiz):
        """List every public quiz field without reusing the serializer."""
        return {
            'id': quiz.pk, 'title': quiz.title,
            'description': quiz.description, 'video_url': quiz.video_url,
            'created_at': quiz.created_at.isoformat().replace('+00:00', 'Z'),
            'updated_at': quiz.updated_at.isoformat().replace('+00:00', 'Z'),
            'questions': [self.expected_question(question)
                          for question in quiz.questions.order_by('id')],
        }

    @contextmanager
    def local_generation(self):
        """Double preparation and persistence; keep real serialization."""
        with patch('quiz_app.services.prepare_quiz', return_value=(URL, {})):
            with patch('quiz_app.services.persist_quiz',
                       side_effect=self.generate_locally) as service:
                yield service

    def assert_success(self, payload):
        """Require exact serialized output and complete persisted mock data."""
        before = super().snapshot()
        with self.local_generation() as service:
            response = post(self.client, 'quizzes', payload,
                            HTTP_ORIGIN='https://frontend.example')
        self.assertEqual(response.status_code, 201)
        service.assert_called_once_with(self.user, URL, {})
        quiz = Quiz.objects.get()
        self.assertEqual(quiz.owner_id, self.user.pk)
        self.assertEqual(Question.objects.count(), 10)
        self.assertEqual(response.json(), self.expected_quiz(quiz))
        self.assertEqual(super().snapshot(), before)
        return response

    def test_successful_mocked_generation(self):
        """Return the full quiz with ten four-option questions on success."""
        response = self.assert_success({'url': URL})
        questions = response.json()['questions']
        self.assertEqual(len(questions), 10)
        for number, question in enumerate(questions):
            expected = [f'Option {number}-{index}' for index in range(4)]
            self.assertEqual(question['question_title'], f'Question {number}')
            self.assertEqual(question['question_options'], expected)
            self.assertEqual(question['answer'], expected[0])

    def test_short_url_normalization(self):
        """Pass the canonical URL to generation and persist that exact URL."""
        self.assert_success({'url': SHORT_URL + '?t=30&si=example'})
        self.assertEqual(Quiz.objects.get().video_url, URL)

    def test_owner_injection(self):
        """Submitted ownership cannot override the authenticated JWT user."""
        other = make_user('other-owner')
        self.assert_success({'url': URL, 'owner': other.pk})
        self.assertFalse(Quiz.objects.filter(owner=other).exists())

    def test_service_failure_hides_sensitive_details(self):
        """Unexpected failures hide diagnostics under either DEBUG setting."""
        for debug in (False, True):
            with self.subTest(debug=debug), override_settings(DEBUG=debug):
                self.assert_service_failure(RuntimeError(SECRET))
