import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.test import SimpleTestCase
from django.utils.dateparse import parse_datetime
from rest_framework.renderers import JSONRenderer

from ..models import Quiz, Question
from ..serializers import (
    QuestionSerializer,
    QuizSerializer,
    QuizCreateSerializer,
)


class QuizSerializerTests(TestCase):
    """Test the official quiz serialization contract."""

    @classmethod
    def setUpTestData(cls):
        """Create reusable test data."""
        cls.user = get_user_model().objects.create_user(
            username='quiz_user',
            email='quiz@example.com',
            password='TestPassword123!',
        )
        cls.quiz = cls.create_quiz('Python Quiz')
        cls.questions = [
            cls.create_question(cls.quiz, number)
            for number in range(10)
        ]

    @classmethod
    def create_quiz(cls, title):
        """Create a quiz for serialization tests."""
        return Quiz.objects.create(
            owner=cls.user,
            title=title,
            description='Python programming',
            video_url='https://www.youtube.com/watch?v=dQw4w9WgXcQ',
        )

    @classmethod
    def create_question(cls, quiz, number):
        """Create a valid question."""
        return Question.objects.create(
            quiz=quiz,
            question_title=f'Question {number}',
            question_options=['Python', 'Java', 'Go', 'Rust'],
            answer='Python',
        )

    def test_quiz_fields(self):
        """Verify the exact quiz response fields."""
        data = QuizSerializer(self.quiz).data
        self.assertEqual(set(data), {
            'id', 'title', 'description', 'video_url',
            'created_at', 'updated_at', 'questions',
        })
        self.assertEqual(data['id'], self.quiz.id)
        self.assertEqual(data['title'], self.quiz.title)
        self.assertEqual(data['description'], self.quiz.description)
        self.assertEqual(data['video_url'], self.quiz.video_url)

    def test_question_fields(self):
        """Verify the exact question response fields."""
        data = QuestionSerializer(self.questions[0]).data
        self.assertEqual(set(data), {
            'id', 'question_title', 'question_options',
            'answer', 'created_at', 'updated_at',
        })
        self.assertEqual(data['id'], self.questions[0].id)
        self.assertEqual(
            data['question_title'], self.questions[0].question_title
        )

    def test_question_options(self):
        """Verify the four answer options."""
        data = QuestionSerializer(self.questions[0]).data
        options = data['question_options']
        self.assertIsInstance(options, list)
        self.assertEqual(len(options), 4)
        self.assertTrue(all(isinstance(item, str) for item in options))
        self.assertEqual(options, self.questions[0].question_options)

    def test_correct_answer(self):
        """Verify the correct answer representation."""
        data = QuestionSerializer(self.questions[0]).data
        self.assertIsInstance(data['answer'], str)
        self.assertEqual(data['answer'], self.questions[0].answer)
        self.assertIn(data['answer'], data['question_options'])

    def test_timestamps(self):
        """Verify timezone-aware timestamps match their model values."""
        objects = [
            (self.quiz, QuizSerializer(self.quiz).data),
            (self.questions[0], QuestionSerializer(self.questions[0]).data),
        ]
        for instance, data in objects:
            for field in ('created_at', 'updated_at'):
                timestamp = parse_datetime(data[field])
                self.assertIsNotNone(timestamp)
                self.assertIsNotNone(timestamp.utcoffset())
                self.assertEqual(timestamp, getattr(instance, field))

    def test_related_questions(self):
        """Exclude questions belonging to other quizzes."""
        other_quiz = self.create_quiz('Other Quiz')
        other_question = self.create_question(other_quiz, 1)
        data = QuizSerializer(self.quiz).data
        ids = [question['id'] for question in data['questions']]
        self.assertEqual(len(ids), 10)
        self.assertNotIn(other_question.id, ids)
        self.assertCountEqual(ids, [q.id for q in self.questions])

    def test_quiz_collection(self):
        """Verify a direct JSON array containing quizzes."""
        self.create_quiz('Second Quiz')
        data = QuizSerializer(Quiz.objects.all(), many=True).data
        payload = json.loads(JSONRenderer().render(data))
        self.assertIsInstance(payload, list)
        self.assertEqual(len(payload), 2)
        self.assertTrue(all('questions' in quiz for quiz in payload))

    def test_private_fields_excluded(self):
        """Exclude internal relationship fields."""
        data = QuizSerializer(self.quiz).data
        self.assertNotIn('owner', data)
        self.assertNotIn('quiz', data['questions'][0])

    def test_question_order(self):
        """Verify explicit ID ordering overrides descending defaults."""
        expected = sorted(question.id for question in self.questions)
        with patch.object(Question._meta, 'ordering', ['-id']):
            self.assertEqual(
                list(self.quiz.questions.values_list('id', flat=True)),
                expected[::-1],
            )
            data = QuizSerializer(self.quiz).data
        ids = [question['id'] for question in data['questions']]
        self.assertEqual(ids, expected)

    def test_read_only_fields(self):
        """Verify that output fields are not writable."""
        for serializer in (QuizSerializer(), QuestionSerializer()):
            self.assertTrue(
                all(field.read_only for field in serializer.fields.values())
            )

    def test_input_is_ignored(self):
        """Verify that submitted output fields are ignored."""
        serializer = QuizSerializer(data={'title': 'Changed'})
        self.assertTrue(serializer.is_valid())
        self.assertEqual(serializer.validated_data, {})

        serializer = QuestionSerializer(data={'answer': 'Changed'})
        self.assertTrue(serializer.is_valid())
        self.assertEqual(serializer.validated_data, {})

    def test_quiz_without_questions(self):
        """Return an empty question array."""
        quiz = self.create_quiz('Empty Quiz')
        self.assertEqual(QuizSerializer(quiz).data['questions'], [])

    def test_empty_quiz_collection(self):
        """Return an empty quiz array."""
        data = QuizSerializer(Quiz.objects.none(), many=True).data
        self.assertEqual(data, [])

    def test_unicode_text(self):
        """Preserve multilingual text in JSON."""
        quiz = self.create_quiz('آموزش Python – Einführung & Übung')
        data = QuizSerializer(quiz).data
        payload = json.loads(JSONRenderer().render(data))
        self.assertEqual(payload['title'], quiz.title)

    def test_frontend_answer_contract(self):
        """Verify compatibility with frontend answer comparison."""
        data = QuizSerializer(self.quiz).data
        questions = data['questions']
        correct_count = sum(
            question['question_options'][0] == question['answer']
            for question in questions
        )
        self.assertEqual(len(questions), 10)
        self.assertEqual(correct_count, 10)


class QuizCreateSerializerTests(SimpleTestCase):
    """Test input validation for quiz creation."""

    def test_url_regressions_return_field_errors(self):
        """Expose URL validation failures under the submitted URL field."""
        base = 'https://www.youtube.com/watch?v=dQw4w9WgXcQ'
        values = (
            '\t' + base, base + '\n', base + '\x7f', base + '&x=%ZZ',
            base + '&v=', 'https://youtu.be/dQw4w9WgXcQ?v=aaaaaaaaaaa',
        )
        for value in values:
            with self.subTest(value=value):
                serializer = QuizCreateSerializer(data={'url': value})
                self.assertFalse(serializer.is_valid())
                self.assertEqual(set(serializer.errors), {'url'})
                self.assertTrue(serializer.errors['url'])

    def test_valid_url(self):
        """Accept a valid standard YouTube URL."""
        url = 'https://www.youtube.com/watch?v=dQw4w9WgXcQ'
        serializer = QuizCreateSerializer(data={'url': url})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data['url'], url)

    def test_short_url_normalization(self):
        """Normalize a shortened URL before returning validated data."""
        serializer = QuizCreateSerializer(
            data={'url': 'https://youtu.be/dQw4w9WgXcQ'}
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(
            serializer.validated_data['url'],
            'https://www.youtube.com/watch?v=dQw4w9WgXcQ',
        )

    def test_missing_url(self):
        """Reject requests without a URL."""
        serializer = QuizCreateSerializer(data={})
        self.assertFalse(serializer.is_valid())
        self.assertIn('url', serializer.errors)

    def test_invalid_url_values(self):
        """Reject invalid URL values and data types."""
        values = (
            None, '', ' ', 123, True, [], {},
            'https://example.com/video',
            'https://youtube.com/watch?v=invalid',
        )
        for value in values:
            with self.subTest(value=value):
                serializer = QuizCreateSerializer(data={'url': value})
                self.assertFalse(serializer.is_valid())
                self.assertIn('url', serializer.errors)

    def test_invalid_request_structure(self):
        """Reject request bodies that are not objects."""
        for value in ([], 'invalid', 123, True):
            with self.subTest(value=value):
                serializer = QuizCreateSerializer(data=value)
                self.assertFalse(serializer.is_valid())
                self.assertIn('non_field_errors', serializer.errors)

    def test_owner_injection(self):
        """Prevent ownership from entering validated data."""
        serializer = QuizCreateSerializer(data={
            'url': 'https://youtu.be/dQw4w9WgXcQ',
            'owner': 999,
        })
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertNotIn('owner', serializer.validated_data)
