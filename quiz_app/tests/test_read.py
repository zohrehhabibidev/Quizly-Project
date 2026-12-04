"""Card 18 HTTP contracts with real cookies and isolated local fixtures."""

from datetime import timedelta
from unittest.mock import patch

from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils.dateparse import parse_datetime
from rest_framework_simplejwt.tokens import RefreshToken

from auth_app.tests.helpers import (
    AuthTestCase, NOW, client_with, make_user, signed_claim,
)
from quiz_app.models import Question, Quiz
from quiz_app.serializers import QuizReadSerializer
from quiz_app.utils import get_quiz_queryset


LIST = '/api/quizzes/'
SECRET = 'private database password: card18-secret'


class QuizReadTests(AuthTestCase):
    """Check published GET schemas without changing creation contracts."""

    def setUp(self):
        """Restore production routes and prohibit accidental generation."""
        super().setUp()
        self.enterContext(override_settings(ROOT_URLCONF='core.urls'))
        self.generator = self.enterContext(patch(
            'quiz_app.services.prepare_quiz',
            side_effect=AssertionError('GET invoked generation'),
        ))

    def snapshot(self):
        """Include every quiz, question, user and token field in snapshots."""
        quizzes = list(Quiz.objects.order_by('id').values())
        return (*super().snapshot(), quizzes,
                list(Question.objects.order_by('id').values()))

    def make_quiz(self, owner=None, created_at=NOW):
        """Persist distinct quizzes and deliberately reverse question IDs."""
        quiz = Quiz.objects.create(
            owner=owner or self.user, title='Quiz title',
            description='Persisted description', created_at=created_at,
            video_url='https://www.youtube.com/watch?v=dQw4w9WgXcQ')
        base = (Question.objects.order_by('-id').values_list(
            'id', flat=True).first() or 0) + 10
        for offset in (3, 1, 2):
            Question.objects.create(
                id=base + offset, quiz=quiz, question_title=f'Q {offset}',
                question_options=['A', 'B', 'C', 'D'], answer='C',
            )
        return quiz

    def get_read(self, path=LIST, status=200, client=None, params=None):
        """Require every GET, including failures, to preserve database rows."""
        before = self.snapshot()
        response = (client or self.client).get(path, params or {})
        self.assertEqual(self.snapshot(), before)
        self.generator.assert_not_called()
        self.assert_no_cookies(response)
        self.assertEqual(response.status_code, status)
        return response

    def assert_question(self, data, question):
        """Assert the independent compact schema and valid answer choices."""
        self.assertEqual(data, {
            'id': question.pk, 'question_title': question.question_title,
            'question_options': question.question_options,
            'answer': question.answer,
        })
        self.assertIsInstance(data['question_options'], list)
        self.assertEqual(len(data['question_options']), 4)
        self.assertTrue(all(isinstance(item, str)
                            for item in data['question_options']))
        self.assertIsInstance(data['answer'], str)
        self.assertIn(data['answer'], data['question_options'])

    def assert_quiz(self, data, quiz):
        """Check public fields, persisted timestamps and question order."""
        self.assertEqual(set(data), {
            'id', 'title', 'description', 'created_at', 'updated_at',
            'video_url', 'questions',
        })
        for field in ('id', 'title', 'description', 'video_url'):
            self.assertEqual(data[field], getattr(quiz, field))
        for field in ('created_at', 'updated_at'):
            self.assertEqual(parse_datetime(data[field]), getattr(quiz, field))
        questions = list(quiz.questions.order_by('id'))
        self.assertEqual(len(data['questions']), len(questions))
        for item, question in zip(data['questions'], questions):
            self.assert_question(item, question)

    def auth_paths(self):
        """Use an existing detail record to rule out incidental 404 results."""
        return (LIST, f'{LIST}{self.make_quiz().pk}/')

    def test_anonymous(self):
        """Both endpoints require an access cookie, even for existing data."""
        for path in self.auth_paths():
            with self.subTest(path=path):
                response = self.get_read(path, 401, client_with())
                self.assertTrue(response['WWW-Authenticate'])

    def test_invalid_access(self):
        """Malformed access cookies cannot authenticate either GET endpoint."""
        client = client_with({'access': 'broken.signature.token'})
        for path in self.auth_paths():
            with self.subTest(path=path):
                self.get_read(path, 401, client)

    def test_expired_access(self):
        """Real signed access tokens must fail after their expiry."""
        raw = signed_claim(self.tokens, 'access', 'exp',
                           int(NOW.timestamp()) - 1)
        for path in self.auth_paths():
            with self.subTest(path=path):
                self.get_read(path, 401, client_with({'access': raw}))

    def test_revoked_access(self):
        """Blacklisting the session rejects an otherwise valid access JWT."""
        RefreshToken(self.tokens['refresh']).blacklist()
        for path in self.auth_paths():
            with self.subTest(path=path):
                self.get_read(path, 401)

    def test_empty_list(self):
        """An owner without quizzes receives an empty direct JSON array."""
        self.assertEqual(self.get_read().json(), [])

    def test_list_contract_and_isolation(self):
        """List all owned quizzes with compact questions and exclude others."""
        first, second = self.make_quiz(), self.make_quiz()
        self.make_quiz(make_user('foreign'))
        data = self.get_read().json()
        self.assertIsInstance(data, list)
        self.assertEqual([item['id'] for item in data], [second.pk, first.pk])
        self.assert_quiz(data[0], second)
        self.assert_quiz(data[1], first)

    def test_owner_query_injection(self):
        """Ownership parameters cannot expose foreign quizzes or questions."""
        owned = self.make_quiz()
        foreign = self.make_quiz(make_user('foreign'))
        for key in ('owner', 'owner_id', 'user', 'user_id', 'owner__id'):
            with self.subTest(key=key):
                data = self.get_read(params={key: foreign.owner_id}).json()
                self.assertIsInstance(data, list)
                self.assertEqual(len(data), 1)
                self.assert_quiz(data[0], owned)

    def test_list_order(self):
        """Creation time outranks ID, with descending ID breaking ties."""
        newest = self.make_quiz(created_at=NOW + timedelta(days=1))
        first, second = self.make_quiz(), self.make_quiz()
        data = self.get_read().json()
        self.assertEqual([item['id'] for item in data],
                         [newest.pk, second.pk, first.pk])

    def test_owned_detail(self):
        """Owned detail exposes the exact compact persisted GET contract."""
        quiz = self.make_quiz()
        self.make_quiz(make_user('foreign'))
        data = self.get_read(f'{LIST}{quiz.pk}/').json()
        quiz.refresh_from_db()
        self.assert_quiz(data, quiz)

    def test_foreign_detail(self):
        """An existing foreign quiz returns the documented forbidden status."""
        quiz = self.make_quiz(make_user('foreign'))
        self.get_read(f'{LIST}{quiz.pk}/', 403)

    def test_missing_detail(self):
        """A valid positive ID without a matching row returns not found."""
        self.get_read(f'{LIST}999999/', 404)

    def test_invalid_detail_ids(self):
        """Malformed, nonpositive and out-of-range identifiers return 404."""
        for value in ('abc', '1.5', '0', '-1', str(2**63), '9' * 100):
            with self.subTest(value=value):
                self.get_read(f'{LIST}{value}/', 404)

    @override_settings(DEBUG=False)
    def test_extremely_long_detail_id(self):
        """URL integer conversion must reject 5000 digits without a 500."""
        self.client.raise_request_exception = False
        self.get_read(f'{LIST}{"9" * 5000}/', 404)

    def measured_get(self, path):
        """Capture only request SQL, keeping snapshot queries outside it."""
        before = self.snapshot()
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(path)
        self.assertEqual(self.snapshot(), before)
        return response, list(queries)

    def assert_read_queries(self, queries):
        """Separate three session/user queries from two quiz data queries."""
        sql = [query['sql'] for query in queries]
        auth = [q for q in sql if 'quiz_app_' not in q]
        data = [q for q in sql if 'quiz_app_' in q]
        self.assertEqual(len(auth), 3, sql)
        self.assertEqual(len(data), 2, sql)
        self.assertEqual(len(queries), 5, sql)
        self.assertEqual(sum('FROM "quiz_app_question"' in q
                             for q in data), 1)

    def test_detail_query_count(self):
        """Owned detail uses three authentication and two data queries."""
        quiz = self.make_quiz()
        response, queries = self.measured_get(f'{LIST}{quiz.pk}/')
        self.assertEqual(response.status_code, 200)
        self.assert_read_queries(queries)
        self.assert_quiz(response.json(), quiz)

    def test_list_query_scaling(self):
        """One and five quizzes must cost the same two data queries."""
        self.make_quiz()
        one, first = self.measured_get(LIST)
        for _ in range(4):
            self.make_quiz()
        many, second = self.measured_get(LIST)
        self.assertEqual((one.status_code, many.status_code), (200, 200),
                         f'Actual SQL counts: {len(first)}, {len(second)}')
        self.assertEqual((len(one.json()), len(many.json())), (1, 5))
        self.assert_read_queries(first)
        self.assert_read_queries(second)
        self.assertEqual(len(first), len(second))

    def test_prefetched_serialization(self):
        """Materialization costs two queries; serialization costs none."""
        for _ in range(5):
            self.make_quiz()
        with self.assertNumQueries(2):
            quizzes = list(get_quiz_queryset().filter(owner=self.user))
        with self.assertNumQueries(0):
            data = QuizReadSerializer(quizzes, many=True).data
        self.assertEqual(len(data), 5)
        for item, quiz in zip(data, quizzes):
            self.assert_quiz(item, quiz)

    @override_settings(DEBUG=False)
    def test_internal_errors_hide_secrets(self):
        """Unhandled read failures must hide private details and traceback."""
        quiz = self.make_quiz()
        self.client.raise_request_exception = False
        for path in (LIST, f'{LIST}{quiz.pk}/'):
            with self.subTest(path=path):
                with patch('quiz_app.views.get_quiz_queryset',
                           side_effect=RuntimeError(SECRET)):
                    response = self.get_read(path, 500)
                self.assertNotContains(response, SECRET, status_code=500)
                self.assertNotContains(response, 'Traceback', status_code=500)
                self.assertNotContains(response, 'RuntimeError',
                                       status_code=500)
