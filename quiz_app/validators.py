from django.apps import apps
from django.core.exceptions import ValidationError


GENERATED_QUESTION_COUNT = 10
QUESTION_OPTION_COUNT = 4


def validate_plain_text(value, allowed_controls=''):
    """Reject non-string input, raw markup and forbidden controls."""
    if not isinstance(value, str):
        raise ValidationError('Expected a string.')
    if '<' in value or '>' in value:
        raise ValidationError('HTML is not allowed.')
    if any((ord(char) < 32 or 127 <= ord(char) <= 159)
           and char not in allowed_controls for char in value):
        raise ValidationError('Control characters are not allowed.')


def validate_question_options(options):
    """Validate the four answer options of a question."""
    if (not isinstance(options, list)
            or len(options) != QUESTION_OPTION_COUNT):
        raise ValidationError("Exactly four options are required.")

    if not all(isinstance(option, str) and option.strip()
               for option in options):
        raise ValidationError("All options must be non-empty strings.")

    if len(set(options)) != QUESTION_OPTION_COUNT:
        raise ValidationError("Answer options must be unique.")


def validate_correct_answer(answer, options):
    """Ensure the correct answer matches an option."""
    if answer not in options:
        raise ValidationError("The answer must match one of the options.")


def validate_generated_fields(value, required_fields):
    """Require a dictionary containing exactly the expected fields."""
    if not isinstance(value, dict) or set(value) != set(required_fields):
        raise ValidationError('Invalid generated quiz fields.')


def normalize_generated_text(value, allowed_controls=''):
    """Validate raw generated text before trimming surrounding whitespace."""
    validate_plain_text(value, allowed_controls)
    if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise ValidationError('Invalid Unicode characters are not allowed.')
    normalized = value.strip()
    if not normalized:
        raise ValidationError('Generated text must not be empty.')
    return normalized


def validate_generated_options(options):
    """Normalize options and reuse their structural and uniqueness checks."""
    if (not isinstance(options, list)
            or len(options) != QUESTION_OPTION_COUNT):
        validate_question_options(options)
    normalized = [normalize_generated_text(option) for option in options]
    validate_question_options(normalized)
    return normalized


def validate_generated_question(question):
    """Return a new question with validated text, options and answer."""
    validate_generated_fields(
        question, ('question_title', 'question_options', 'answer'))
    title = normalize_generated_text(question['question_title'])
    options = validate_generated_options(question['question_options'])
    answer = normalize_generated_text(question['answer'])
    validate_correct_answer(answer, options)
    return {'question_title': title, 'question_options': options,
            'answer': answer}


def validate_generated_questions(questions):
    """Require ten validated questions with distinct normalized titles."""
    if (not isinstance(questions, list)
            or len(questions) != GENERATED_QUESTION_COUNT):
        raise ValidationError('Exactly ten questions are required.')
    normalized = [validate_generated_question(item) for item in questions]
    titles = [item['question_title'] for item in normalized]
    if len(set(titles)) != len(titles):
        raise ValidationError('Question titles must be unique.')
    return normalized


def validate_generated_quiz(data):
    """Return a new validated quiz without changing the generated input."""
    validate_generated_fields(data, ('title', 'description', 'questions'))
    title = normalize_generated_text(data['title'])
    quiz_model = apps.get_model('quiz_app', 'Quiz')
    if len(title) > quiz_model._meta.get_field('title').max_length:
        raise ValidationError('Generated quiz title is too long.')
    description = normalize_generated_text(data['description'], '\t\r\n')
    questions = validate_generated_questions(data['questions'])
    return {'title': title, 'description': description,
            'questions': questions}
