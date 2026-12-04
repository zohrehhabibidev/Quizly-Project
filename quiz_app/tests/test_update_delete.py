"""Card 19 contracts and scoped mutation robustness regressions."""

import json
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import urlencode

from django.db import DatabaseError, connection
from django.db.models.signals import post_delete
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils.dateparse import parse_datetime
from rest_framework.test import APITransactionTestCase
from rest_framework_simplejwt.tokens import RefreshToken

from auth_app.tests.helpers import (
    AuthFixtures, AuthTestCase, NOW, client_with, make_user, signed_claim,
)
from auth_app.utils import generate_tokens
from quiz_app.models import Question, Quiz


COLLECTION = '/api/quizzes/'
SECRET = 'private database credential: card19-secret'
FIELDS = ('title', 'description')
FORBIDDEN = ('id', 'owner', 'owner_id', 'user', 'user_id', 'video_url',
             'questions', 'created_at', 'updated_at', 'unknown')


class QuizMutationTests(AuthTestCase):
    """Use production routes, middleware, JWT cookies and isolated rows."""

    def setUp(self):
        """Create deterministic owned data and forbid generation calls."""
        super().setUp()
        self.enterContext(override_settings(ROOT_URLCONF='core.urls'))
        self.generator = self.enterContext(patch(
            'quiz_app.services.prepare_quiz',
            side_effect=AssertionError('Mutation invoked generation'),
        ))
        self.quiz = self.make_quiz()
        self.path = f'{COLLECTION}{self.quiz.pk}/'
        self.addCleanup(self.generator.assert_not_called)

    def make_quiz(self, owner=None):
        """Insert questions out of ID order to expose ordering mistakes."""
        quiz = Quiz.objects.create(
            owner=owner or self.user, title='Original title',
            description='Original description', created_at=NOW,
            video_url='https://www.youtube.com/watch?v=dQw4w9WgXcQ')
        base = (Question.objects.order_by('-id').values_list(
            'id', flat=True).first() or 0) + 10
        for offset in (3, 1, 2):
            Question.objects.create(
                id=base + offset, quiz=quiz, question_title=f'Q {offset}',
                question_options=['A', 'B', 'C', 'D'], answer='B')
        return quiz

    def snapshot(self):
        """Include every quiz, question, user and authentication row."""
        return (*super().snapshot(),
                list(Quiz.objects.order_by('id').values()),
                list(Question.objects.order_by('id').values()))

    def send(self, method='patch', data=None, client=None, path=None,
             **headers):
        """Send real JSON with an explicitly trusted default Origin."""
        headers.setdefault('HTTP_ORIGIN', 'http://testserver')
        response = getattr(client or self.client, method)(
            path or self.path, {} if data is None else data,
            format='json', **headers)
        self.assert_no_cookies(response)
        return response

    def rejected(self, send, status=400):
        """Require failed requests to preserve all persisted fields."""
        before = self.snapshot()
        response = send()
        self.assertEqual(self.snapshot(), before)
        self.assert_no_cookies(response)
        self.assertEqual(response.status_code, status)
        return response

    def raw(self, body, content_type='application/json'):
        """Exercise actual JSON, form and multipart parsing."""
        return self.client.patch(
            self.path, body, content_type=content_type,
            HTTP_ORIGIN='http://testserver')

    def expected_question(self, question):
        """Define compact question output independently of serializers."""
        return {'id': question.pk, 'question_title': question.question_title,
                'question_options': question.question_options,
                'answer': question.answer}

    def assert_quiz(self, data, quiz):
        """Assert exact public schema, timestamps and ordered questions."""
        self.assertEqual(set(data), {
            'id', 'title', 'description', 'video_url', 'created_at',
            'updated_at', 'questions'})
        for field in ('id', 'title', 'description', 'video_url'):
            self.assertEqual(data[field], getattr(quiz, field))
        for field in ('created_at', 'updated_at'):
            self.assertEqual(parse_datetime(data[field]), getattr(quiz, field))
        self.assertEqual(data['questions'], [self.expected_question(q)
                         for q in quiz.questions.order_by('id')])

    def successful_patch(self, payload):
        """Require only editable fields and update time to change."""
        before = self.snapshot()
        with patch('django.utils.timezone.now', return_value=NOW
                   + timedelta(minutes=1)):
            response = self.send(data=payload)
        self.assertEqual(response.status_code, 200)
        self.quiz.refresh_from_db()
        self.assert_quiz(response.json(), self.quiz)
        after = self.snapshot()
        self.assertEqual(after[-2], [dict(
            before[-2][0], **payload, updated_at=NOW + timedelta(minutes=1))])
        self.assertEqual(after[:-2] + after[-1:], before[:-2] + before[-1:])
        self.assertNotEqual(before[-2][0]['updated_at'], self.quiz.updated_at)

    def test_title_only(self):
        """A partial title update preserves the description."""
        self.successful_patch({'title': 'Updated title'})

    def test_description_only(self):
        """A partial description update preserves the title."""
        self.successful_patch({'description': 'Updated description'})

    def test_both_fields(self):
        """Both editable fields persist in one request."""
        self.successful_patch({'title': 'New', 'description': 'New text'})

    def test_empty_object(self):
        """Empty JSON succeeds without any database or timestamp changes."""
        response = self.rejected(lambda: self.send(), 200)
        self.assert_quiz(response.json(), self.quiz)

    def test_unicode_and_punctuation(self):
        """Legitimate multilingual text and punctuation survive unchanged."""
        self.successful_patch({
            'title': 'آموزش – Übung 😀',
            'description': 'Café: "yes", it\'s 50% & fine.'})

    def test_title_boundary(self):
        """Exactly 255 title characters are valid."""
        self.successful_patch({'title': 'é' * 255})

    def test_long_description(self):
        """TextField descriptions have no invented 255-character limit."""
        self.successful_patch({'description': 'Long text. ' * 9999 + 'End'})

    def test_invalid_field_values(self):
        """Reject blank, null and every non-string JSON type per field."""
        for field in FIELDS:
            for value in ('', ' \t\r\n', None, 1, 1.5, True, False, [], {}):
                with self.subTest(field=field, value=value):
                    response = self.rejected(
                        lambda: self.send(data={field: value}))
                    self.assertIn(field, response.json())

    def test_title_over_limit(self):
        """Oversized titles fail before any write."""
        self.rejected(lambda: self.send(data={'title': 'a' * 256}))

    def test_top_level_json(self):
        """Reject JSON arrays, scalars and null without writes."""
        for value in ([], ['x'], 'text', 1, 1.5, True, False, None):
            with self.subTest(value=value):
                self.rejected(lambda: self.raw(json.dumps(value)))

    def test_malformed_json(self):
        """Malformed bodies produce parser errors without writes."""
        for value in ('{"title":', '{bad}', '{"title":"x",}'):
            with self.subTest(value=value):
                self.rejected(lambda: self.raw(value))

    def test_forbidden_fields(self):
        """Unknown and read-only fields reject alone and with valid text."""
        for field in FORBIDDEN:
            for prefix in ({}, {'title': 'Must not persist'}):
                with self.subTest(field=field, prefix=prefix):
                    response = self.rejected(lambda: self.send(
                        data={**prefix, field: 'injected'}))
                    self.assertIn(field, response.json())

    def test_valid_combined_with_invalid(self):
        """Validation is all-or-nothing for both editable fields."""
        for payload in ({'title': 'Valid', 'description': None},
                        {'title': '', 'description': 'Valid'}):
            with self.subTest(payload=payload):
                self.rejected(lambda: self.send(data=payload))

    def test_raw_angles_and_html(self):
        """Agreed limited mitigation rejects raw angles in either field."""
        for field in FIELDS:
            for value in ('<script>alert(1)</script>', '<b>text</b>',
                          'a < b', 'a > b', '<img src=x onerror=alert(1)>',
                          '<svg onload=alert(1)>'):
                with self.subTest(field=field, value=value):
                    self.rejected(lambda: self.send(data={field: value}))

    def test_json_escaped_html(self):
        """JSON Unicode escapes cannot bypass markup rejection."""
        for field in FIELDS:
            for value in ('<script>alert(1)</script>',
                          '<img src=x onerror=alert(1)>',
                          '<svg onload=alert(1)>'):
                with self.subTest(field=field, value=value):
                    body = json.dumps({field: value}).replace(
                        '<', r'\u003c').replace('>', r'\u003e')
                    self.rejected(lambda: self.raw(body))

    def test_encoded_legitimate_text(self):
        """Encoded text stays literal; this API does not render HTML."""
        for field in FIELDS:
            for value in ('&lt;b&gt;text&lt;/b&gt;', '%3Cscript%3E',
                          '＜text＞', 'سلام & Grüße'):
                with self.subTest(field=field, value=value):
                    response = self.send(data={field: value})
                    self.assertEqual(response.status_code, 200)
                    self.quiz.refresh_from_db()
                    self.assertEqual(getattr(self.quiz, field), value)
                    self.assertEqual(response.json()[field], value)

    def test_null_characters(self):
        """NUL characters are invalid in either editable field."""
        for field in FIELDS:
            with self.subTest(field=field):
                self.rejected(lambda: self.send(data={field: 'a\x00b'}))

    def test_forbidden_control_characters(self):
        """C0, DEL and C1 controls fail before writes in either field."""
        for field in FIELDS:
            for code in (*range(32), *range(127, 160)):
                if field == 'description' and chr(code) in '\t\r\n':
                    continue
                with self.subTest(field=field, code=code):
                    self.rejected(lambda: self.send(
                        data={field: f'a{chr(code)}b'}))

    def test_multiline_description(self):
        """Tabs and both line ending styles survive a description update."""
        self.successful_patch({'description': 'First\r\n\tSecond\nThird'})

    def test_alternative_parsers_reject_forbidden_data(self):
        """Neither form nor multipart may bypass forbidden/HTML checks."""
        for content_type in ('application/x-www-form-urlencoded',
                             'multipart/form-data; boundary=Card19'):
            for key, value in (('owner_id', '999'), ('title', '<b>bad</b>'),
                               ('title', 'a\tb'), ('description', 'a\x85b')):
                with self.subTest(parser=content_type, key=key):
                    body = self.form_body(content_type, key, value)
                    self.rejected(lambda: self.raw(body, content_type))

    def form_body(self, content_type, key, value):
        """Build exact parser input without mocking request data."""
        if content_type.startswith('application/'):
            return urlencode({key: value})
        return (f'--Card19\r\nContent-Disposition: form-data; '
                f'name="{key}"\r\n\r\n{value}\r\n--Card19--\r\n')

    def test_valid_alternative_parsers(self):
        """Form parsers preserve titles and multiline descriptions."""
        for content_type in ('application/x-www-form-urlencoded',
                             'multipart/form-data; boundary=Card19'):
            for field, value in (('title', 'Valid title'),
                                 ('description', 'First\r\n\tSecond\nThird')):
                with self.subTest(parser=content_type, field=field):
                    response = self.raw(self.form_body(
                        content_type, field, value), content_type)
                    self.assertEqual(response.status_code, 200)
                    self.quiz.refresh_from_db()
                    self.assertEqual(getattr(self.quiz, field), value)
                    self.assert_quiz(response.json(), self.quiz)

    def test_repeated_form_keys(self):
        """Both form parsers reject repeats regardless of value order."""
        for content_type in ('application/x-www-form-urlencoded',
                             'multipart/form-data; boundary=Card19'):
            for field in FIELDS:
                for values in (('<b>bad</b>', 'Safe'),
                               ('Safe', '<b>bad</b>'), ('One', 'Two')):
                    with self.subTest(parser=content_type, field=field,
                                      values=values):
                        body = self.repeated_form_body(
                            content_type, field, values)
                        self.rejected(lambda: self.raw(body, content_type))

    def repeated_form_body(self, content_type, field, values):
        """Build repeated keys with real parser syntax."""
        if content_type.startswith('application/'):
            return urlencode([(field, value) for value in values])
        parts = [self.form_body(content_type, field, value).removesuffix(
            '--Card19--\r\n') for value in values]
        return ''.join(parts) + '--Card19--\r\n'

    def assert_both_rejected(self, client, status=401, **headers):
        """Apply identical no-write assertions to both unsafe methods."""
        for method in ('patch', 'delete'):
            with self.subTest(method=method):
                self.rejected(lambda: self.send(
                    method, {'title': 'Attack'}, client, **headers), status)

    def test_anonymous(self):
        """Trusted origins do not replace authentication."""
        self.assert_both_rejected(client_with())

    def test_invalid_access(self):
        """Reject malformed access signatures."""
        self.assert_both_rejected(client_with({'access': 'broken.token'}))

    def test_expired_access(self):
        """Reject a signed access JWT with expired claims."""
        raw = signed_claim(self.tokens, 'access', 'exp',
                           int(NOW.timestamp()) - 1)
        self.assert_both_rejected(client_with({'access': raw}))

    def test_revoked_access(self):
        """A revoked refresh session also invalidates its access token."""
        RefreshToken(self.tokens['refresh']).blacklist()
        self.assert_both_rejected(self.client)

    def test_refresh_as_access(self):
        """Refresh token type cannot authenticate an access cookie."""
        self.assert_both_rejected(client_with(
            {'access': self.tokens['refresh']}))

    def test_foreign_quiz_and_ownership_injection(self):
        """Submitted owner fields cannot authorize access to foreign data."""
        foreign = self.make_quiz(make_user('foreign'))
        self.path = f'{COLLECTION}{foreign.pk}/'
        for field in ('owner', 'owner_id', 'user', 'user_id'):
            for method in ('patch', 'delete'):
                with self.subTest(field=field, method=method):
                    self.rejected(lambda: self.send(
                        method, {field: self.user.pk}), 403)

    def test_foreign_quiz_without_injection(self):
        """Both methods return the official 403 for foreign quizzes."""
        foreign = self.make_quiz(make_user('foreign'))
        self.path = f'{COLLECTION}{foreign.pk}/'
        self.assert_both_rejected(self.client, 403)

    def test_untrusted_and_missing_origins(self):
        """Origin middleware blocks untrusted and absent origin evidence."""
        for headers in ({'HTTP_ORIGIN': 'https://evil.example'},
                        {'HTTP_ORIGIN': None}):
            with self.subTest(headers=headers):
                self.assert_both_rejected(self.client, 403, **headers)

    def test_trusted_origin_and_referer(self):
        """Trusted frontend Origin and existing Referer fallback work."""
        for headers in ({'HTTP_ORIGIN': 'https://frontend.example'},
                        {'HTTP_ORIGIN': None,
                         'HTTP_REFERER': 'https://frontend.example/page'}):
            for method, status in (('patch', 200), ('delete', 204)):
                with self.subTest(headers=headers, method=method):
                    quiz = self.make_quiz()
                    response = self.send(method, path=f'{COLLECTION}'
                                         f'{quiz.pk}/', **headers)
                    self.assertEqual(response.status_code, status)

    @override_settings(DEBUG=False)
    def test_missing_and_invalid_ids(self):
        """Missing, invalid and oversized IDs never mutate data."""
        self.client.raise_request_exception = False
        for value in ('999999', '0', '-1', 'abc', '1.5', str(2**63),
                      '9' * 100, '9' * 5000):
            for method in ('patch', 'delete'):
                with self.subTest(value=value[:25], method=method):
                    self.rejected(lambda: self.send(
                        method, path=f'{COLLECTION}{value}/'), 404)

    def test_collection_methods(self):
        """Collection PATCH and DELETE are rejected with no writes."""
        for method in ('patch', 'delete'):
            with self.subTest(method=method):
                self.rejected(lambda: self.send(
                    method, {'title': 'Attack'}, path=COLLECTION), 405)

    def test_delete_cascade_and_isolation(self):
        """Delete only the target quiz and all of its question rows."""
        self.make_quiz()
        other = make_user('other')
        generate_tokens(other)
        self.make_quiz(other)
        before = self.snapshot()
        self.assert_deleted_response(self.send('delete'))
        expected = (*before[:-2],
                    [q for q in before[-2] if q['id'] != self.quiz.pk],
                    [q for q in before[-1] if q['quiz_id'] != self.quiz.pk])
        self.assertEqual(self.snapshot(), expected)
        self.assertEqual(self.client.get(self.path).status_code, 404)
        self.rejected(lambda: self.send('delete'), 404)

    def assert_deleted_response(self, response):
        """Require the precise empty success response."""
        self.assertEqual((response.status_code, response.content), (204, b''))

    def assert_hidden_failure(self, send):
        """Require generic failure and complete persisted-state rollback."""
        self.client.raise_request_exception = False
        response = self.rejected(send, 500)
        for detail in (SECRET, 'Traceback', 'DatabaseError'):
            self.assertNotContains(response, detail, status_code=500)

    @override_settings(DEBUG=False)
    def test_update_database_failure(self):
        """A failed save cannot report success or leak database details."""
        with patch.object(Quiz, 'save', side_effect=DatabaseError(SECRET)):
            self.assert_hidden_failure(lambda: self.send(
                data={'title': 'Must not persist'}))

    @override_settings(DEBUG=False)
    def test_delete_database_failure(self):
        """A failed deletion cannot report success or leak details."""
        with patch.object(Quiz, 'delete', side_effect=DatabaseError(SECRET)):
            self.assert_hidden_failure(lambda: self.send('delete'))

    def update_then_fail(self, instance, *args, **kwargs):
        """Perform actual SQL before raising to expose missing atomicity."""
        self.original_save(instance, *args, **kwargs)
        self.assertEqual(Quiz.objects.get(pk=instance.pk).title, 'Written')
        raise DatabaseError(SECRET)

    @override_settings(DEBUG=False)
    def test_update_rollback_after_write(self):
        """Robustness: a failed request should roll back completed SQL."""
        self.original_save = Quiz.save
        with patch.object(Quiz, 'save', autospec=True,
                          side_effect=self.update_then_fail):
            self.assert_hidden_failure(lambda: self.send(
                data={'title': 'Written'}))

    def concurrent_change_then_save(self, instance, *args, **kwargs):
        """Inject an unrelated SQL change between loading and saving."""
        Quiz.objects.filter(pk=instance.pk).update(description='Concurrent')
        return self.original_save(instance, *args, **kwargs)

    def test_partial_update_preserves_concurrent_unrelated_field(self):
        """Robustness: PATCH title must not overwrite a newer description."""
        self.original_save = Quiz.save
        with patch.object(Quiz, 'save', autospec=True,
                          side_effect=self.concurrent_change_then_save):
            response = self.send(data={'title': 'New title'})
        self.assertEqual(response.status_code, 200)
        self.quiz.refresh_from_db()
        self.assertEqual(response.json()['description'], 'Concurrent')
        self.assertEqual(self.quiz.description, 'Concurrent')
        self.assertEqual(self.quiz.title, 'New title')

    def test_patch_reuses_prefetched_questions(self):
        """PATCH reads questions once regardless of their number."""
        for count in (0, 20):
            for number in range(count):
                Question.objects.create(
                    quiz=self.quiz, question_title=str(number),
                    question_options=['A', 'B', 'C', 'D'], answer='A')
            with CaptureQueriesContext(connection) as queries:
                response = self.send(data={'title': 'Measured'})
            self.assertEqual(response.status_code, 200)
            reads = [q for q in queries if
                     'FROM "quiz_app_question"' in q['sql']]
            self.assertEqual(len(reads), 1, list(queries))
            self.assertEqual(len(response.json()['questions']), 3 + count)

    def test_get_contract_after_patch(self):
        """PATCH and subsequent detail GET expose the same exact schema."""
        response = self.send(data={'description': 'Persisted'})
        self.assertEqual(response.status_code, 200)
        detail = self.client.get(self.path)
        self.assertEqual(detail.status_code, 200)
        self.quiz.refresh_from_db()
        self.assert_quiz(detail.json(), self.quiz)
        self.assertEqual(response.json(), detail.json())

    def full_question(self, question):
        """Define the unchanged POST question contract independently."""
        data = self.expected_question(question)
        for field in ('created_at', 'updated_at'):
            data[field] = getattr(question, field).isoformat().replace(
                '+00:00', 'Z')
        return data

    def post_existing_quiz(self):
        """Double preparation and persistence, retaining real serialization."""
        with patch('quiz_app.services.prepare_quiz',
                   return_value=(self.quiz.video_url, {})):
            with patch('quiz_app.services.persist_quiz', return_value=self.quiz):
                return self.client.post(
                    COLLECTION, {'url': self.quiz.video_url}, format='json',
                    HTTP_ORIGIN='http://testserver')

    def test_post_response_contract(self):
        """POST retains full question timestamps rather than compact GET."""
        response = self.post_existing_quiz()
        self.assertEqual(response.status_code, 201)
        expected = self.client.get(self.path).json()
        self.assert_quiz(expected, self.quiz)
        expected['questions'] = [self.full_question(q)
                                 for q in self.quiz.questions.order_by('id')]
        self.assertEqual(response.json(), expected)


class QuizCascadeRollbackTests(AuthFixtures, APITransactionTestCase):
    """Observe real cascade transaction rollback without TestCase atomics."""

    make_quiz = QuizMutationTests.make_quiz
    send = QuizMutationTests.send
    raw = QuizMutationTests.raw
    rejected = QuizMutationTests.rejected
    assert_hidden_failure = QuizMutationTests.assert_hidden_failure

    def setUp(self):
        """Initialize guarded JWT fixtures and production routing."""
        super().setUp()
        self.enterContext(override_settings(ROOT_URLCONF='core.urls'))
        self.quiz = self.make_quiz()
        self.path = f'{COLLECTION}{self.quiz.pk}/'
        self.generator = self.enterContext(patch(
            'quiz_app.services.prepare_quiz',
            side_effect=AssertionError('DELETE invoked generation')))
        self.addCleanup(self.generator.assert_not_called)

    def snapshot(self):
        """Capture all rows before and after the real transaction exits."""
        return (*super().snapshot(),
                list(Quiz.objects.order_by('id').values()),
                list(Question.objects.order_by('id').values()))

    def cascade_then_fail(self, sender, instance, **kwargs):
        """Verify question DELETE SQL executed before injecting failure."""
        self.assertFalse(Question.objects.filter(pk=instance.pk).exists())
        self.cascade_observed = True
        raise DatabaseError(SECRET)

    @override_settings(DEBUG=False)
    def test_cascade_rollback_after_write(self):
        """Django's cascade must roll back deleted questions and quiz."""
        self.cascade_observed = False
        post_delete.connect(self.cascade_then_fail, sender=Question)
        try:
            self.assert_hidden_failure(lambda: self.send('delete'))
        finally:
            post_delete.disconnect(self.cascade_then_fail, sender=Question)
        self.assertTrue(self.cascade_observed)
