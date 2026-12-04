"""Independent offline Gemini contracts; execution is developer-deferred.

Retry tests exercise the installed SDK policy through Tenacity, not HTTP.
Cleanup exceptions replace earlier failures, retaining Python's context chain.
Direct factory users must protect request, response and cleanup logging too.
Protection covers the pinned SDK loggers, not external instrumentation.
"""

import json
import logging
import runpy
from contextvars import Context
from unittest.mock import Mock, patch

import httpx2
import tenacity
from django.test import SimpleTestCase, override_settings
from google.auth.exceptions import TransportError
from google.genai import _api_client, errors, types
from pydantic import ValidationError as SDKValidationError

from .. import utils


SECRET = 'fake-key-transcript-sensitive-9271'
INVALID = 'Invalid generated quiz.'
INCOMPLETE = 'Gemini response blocked or incomplete.'
NETWORK = 'Gemini network failure.'
LOGGERS = (
    'google_genai._api_client', 'google_genai.models',
    'google_genai.types', 'google_genai._transformers',
    'google_genai._common', 'httpx2', 'httpcore2.connection',
    'httpcore2.http11', 'httpcore2.http2', 'httpcore2.proxy',
    'httpcore2.socks',
)


def quiz_data():
    """Define ten questions independently of production constants."""
    return {
        'title': 'Languages', 'description': 'Language facts.',
        'questions': [
            {'question_title': f'Question {number}?',
             'question_options': ['Python', 'Java', 'Go', 'Rust'],
             'answer': 'Python'} for number in range(10)
        ],
    }


def sdk_response(text=None, parts=None, finish='STOP'):
    """Build real SDK models without network or credentials."""
    if parts is None:
        parts = [types.Part(text=json.dumps(quiz_data())
                            if text is None else text)]
    return types.GenerateContentResponse(candidates=[types.Candidate(
        finish_reason=finish, content=types.Content(parts=parts))])


def api_error(code):
    """Use actual SDK exceptions with deliberately sensitive diagnostics."""
    cls = errors.ClientError if 400 <= code < 500 else errors.ServerError
    return cls(code, {'error': {'message': SECRET}})


@override_settings(GEMINI_API_KEY=' fake-key ', GEMINI_MODEL=' model-test ')
class GeminiCase(SimpleTestCase):
    """Share only network-boundary mocks and exact safe assertions."""

    def setUp(self):
        """Mock the client boundary and register factory cleanup."""
        self.client = Mock()
        self.client.__enter__ = Mock(return_value=self.client)
        self.client.__exit__ = Mock(return_value=False)
        self.client.models.generate_content.return_value = sdk_response()
        factory = patch.object(utils.genai, 'Client', return_value=self.client)
        self.factory = factory.start()
        self.addCleanup(factory.stop)

    def generate(self, transcript=SECRET):
        """Generate quiz content through the mocked client boundary."""
        return utils.generate_quiz_content(transcript)

    def assert_safe(self, message, operation=None):
        """Require the exact public error without sensitive content."""
        with self.assertRaises(utils.GeminiIntegrationError) as caught:
            (operation or self.generate)()
        self.assertEqual(str(caught.exception), message)
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertNotIn('fake-key', str(caught.exception))


class ConfigurationTests(GeminiCase):
    """A: configuration, initialization and constructor boundaries."""

    def test_normalization_and_explicit_client(self):
        """Normalize settings and explicitly disable Vertex AI."""
        self.assertEqual(utils.get_gemini_config(), ('fake-key', 'model-test'))
        utils.create_gemini_client()
        kwargs = self.factory.call_args.kwargs
        self.assertEqual(kwargs['api_key'], 'fake-key')
        self.assertIs(kwargs['vertexai'], False)

    def test_invalid_settings_before_creation(self):
        """Reject invalid settings before constructing a client."""
        for name in ('GEMINI_API_KEY', 'GEMINI_MODEL'):
            for value in (None, '', ' \t', 1, False, [], {}):
                with self.subTest(name=name, value=value):
                    with override_settings(**{name: value}):
                        self.assert_safe('Gemini configuration unavailable.')
        self.factory.assert_not_called()

    def test_missing_settings(self):
        """Reject missing configuration without creating a client."""
        with patch.object(utils, 'settings', object()):
            self.assert_safe('Gemini configuration unavailable.')
        self.factory.assert_not_called()

    def test_fresh_clients(self):
        """Create a fresh client for each factory call."""
        first, second = Mock(), Mock()
        self.factory.side_effect = [first, second]
        self.assertIs(utils.create_gemini_client(), first)
        self.assertIs(utils.create_gemini_client(), second)
        self.assertEqual(self.factory.call_count, 2)

    def test_no_import_time_initialization(self):
        """Import utilities without constructing a Gemini client."""
        namespace = runpy.run_module('quiz_app.utils',
                                     run_name='quiz_app._gemini_import_probe')
        self.assertIn('create_gemini_client', namespace)
        self.factory.assert_not_called()

    def test_exact_http_options(self):
        """Require the exact timeout and retry configuration."""
        options = utils.build_gemini_http_options()
        self.assertEqual(options.timeout, 60000)
        retry = options.retry_options
        self.assertEqual((retry.attempts, retry.initial_delay, retry.max_delay,
                          retry.exp_base, retry.jitter), (3, 1, 5, 2, 1))
        self.assertEqual(retry.http_status_codes, [500, 502, 503, 504])

    def test_constructor_expected_failures(self):
        """Map expected constructor failures to safe public errors."""
        for error, message in ((TransportError(SECRET), NETWORK),
                               (OSError(SECRET), NETWORK),
                               (api_error(401),
                                'Gemini authentication or permission failure.'
                                )):
            with self.subTest(error=type(error)):
                self.factory.side_effect = error
                self.assert_safe(message)

    def test_constructor_programming_error(self):
        """Propagate constructor programming errors unchanged."""
        self.factory.side_effect = TypeError(SECRET)
        with self.assertRaisesRegex(TypeError, SECRET):
            self.generate()


class RequestTests(GeminiCase):
    """B: request contract and real Card 23 validation."""

    def test_model_and_lossless_separate_contents(self):
        """Keep transcript JSON lossless and separate from instructions."""
        text = '  سلام Grüße 中文\n"quoted" \\ end  '
        self.assertEqual(self.generate(text), quiz_data())
        kwargs = self.client.models.generate_content.call_args.kwargs
        self.assertEqual(kwargs['model'], 'model-test')
        self.assertEqual(json.loads(kwargs['contents']), text)
        self.assertEqual(kwargs['contents'], json.dumps(text,
                                                      ensure_ascii=False))
        self.assertEqual(kwargs['config'].system_instruction,
                         utils.QUIZ_PROMPT_INSTRUCTIONS)
        self.assertNotIn(text, kwargs['config'].system_instruction)

    def test_generation_options(self):
        """Require JSON output and disable automatic tool continuation."""
        config = utils.build_quiz_generation_config()
        self.assertEqual(config.response_mime_type, 'application/json')
        self.assertEqual(config.candidate_count, 1)
        self.assertEqual(config.max_output_tokens, 8192)
        self.assertIs(config.automatic_function_calling.disable, True)
        self.assertIs(config.automatic_continuation, False)

    def test_independent_exact_schema(self):
        """Compare the full schema with an independent expectation."""
        string = {'type': 'string'}
        options = dict(type='array', minItems=4, maxItems=4, items=string)
        props = dict(question_title=string, question_options=options,
                     answer=string)
        item = dict(type='object', additionalProperties=False,
                    properties=props, required=list(props))
        questions = dict(type='array', minItems=10, maxItems=10, items=item)
        fields = dict(title=string, description=string, questions=questions)
        expected = dict(type='object', additionalProperties=False,
                        properties=fields, required=list(fields))
        self.assertEqual(utils.build_quiz_generation_config()
                         .response_json_schema, expected)

    def test_real_parser_and_validator_normalize(self):
        """Exercise real response parsing and title normalization."""
        data = quiz_data()
        data['title'] = '  Languages  '
        self.client.models.generate_content.return_value = sdk_response(
            json.dumps(data))
        with patch.object(utils, 'parse_quiz_response',
                          wraps=utils.parse_quiz_response) as parser:
            self.assertEqual(self.generate(), quiz_data())
        parser.assert_called_once_with(json.dumps(data))


class BoundaryTests(GeminiCase):
    """C: exact resource limits with no truncation."""

    def test_invalid_input_before_client(self):
        """Reject invalid transcripts before client construction."""
        for value in (None, 42, False, [], {}, '', ' \t\n', '\ud800',
                      'a\udfff', 'x' * 100001):
            with self.subTest(value=repr(value)[:50]):
                self.assert_safe('Invalid transcript.',
                                 lambda: self.generate(value))
        self.factory.assert_not_called()

    def test_allowed_transcript_lengths_losslessly(self):
        """Preserve transcripts at both accepted length boundaries."""
        for size in (99999, 100000):
            with self.subTest(size=size):
                self.generate('x' * size)
                kwargs = self.client.models.generate_content.call_args.kwargs
                self.assertEqual(json.loads(kwargs['contents']), 'x' * size)

    def test_response_lengths(self):
        """Parse complete responses at both accepted length boundaries."""
        raw = json.dumps(quiz_data())
        for size in (99999, 100000):
            text = raw + ' ' * (size - len(raw))
            response = sdk_response(text)
            self.client.models.generate_content.return_value = response
            with patch.object(utils, 'parse_quiz_response',
                              wraps=utils.parse_quiz_response) as parser:
                self.assertEqual(self.generate(), quiz_data())
            parser.assert_called_once_with(text)

    def test_oversized_response_before_parser(self):
        """Reject oversized responses before invoking the parser."""
        raw = json.dumps(quiz_data())
        text = raw + ' ' * (100001 - len(raw))
        self.client.models.generate_content.return_value = sdk_response(text)
        with patch.object(utils, 'parse_quiz_response') as parser:
            self.assert_safe(INVALID)
        parser.assert_not_called()


class ResponseTests(GeminiCase):
    """D: genuine SDK response models, strict JSON and structure."""

    def check_response(self, response, message=INCOMPLETE):
        """Require a safe error for the supplied SDK response."""
        self.client.models.generate_content.return_value = response
        self.assert_safe(message)

    def test_stop_response(self):
        """Accept a complete response with the STOP finish reason."""
        self.assertEqual(self.generate(), quiz_data())

    def test_candidate_cardinality(self):
        """Reject responses without exactly one candidate."""
        for candidates in (None, [], sdk_response().candidates * 2):
            self.check_response(types.GenerateContentResponse(
                candidates=candidates))

    def test_prompt_blocking(self):
        """Accept only the unspecified prompt block reason."""
        for reason in types.BlockedReason:
            response = sdk_response()
            feedback = types.GenerateContentResponsePromptFeedback(
                block_reason=reason)
            response.prompt_feedback = feedback
            if reason == types.BlockedReason.BLOCKED_REASON_UNSPECIFIED:
                self.assertEqual(utils.parse_gemini_quiz(response),
                                 quiz_data())
            else:
                self.check_response(response)

    def test_unsuccessful_finish_reasons(self):
        """Reject missing and non-STOP finish reasons."""
        for reason in (None, *types.FinishReason):
            if reason != types.FinishReason.STOP:
                with self.subTest(reason=reason):
                    self.check_response(sdk_response(finish=reason))

    def test_missing_content_and_parts(self):
        """Reject responses missing candidate content or parts."""
        for content in (None, types.Content(), types.Content(parts=[])):
            response = sdk_response()
            response.candidates[0].content = content
            self.check_response(response)

    def test_missing_empty_whitespace_text(self):
        """Reject absent, empty and whitespace-only response text."""
        for parts in ([types.Part()], [types.Part(text='')],
                      [types.Part(text=' \t\n')]):
            self.check_response(sdk_response(parts=parts))

    def test_split_text(self):
        """Join split text parts before parsing the quiz."""
        text = json.dumps(quiz_data())
        response = sdk_response(parts=[types.Part(text=text[:50]),
                                       types.Part(text=text[50:])])
        self.assertEqual(utils.parse_gemini_quiz(response), quiz_data())

    def test_thought_excluded(self):
        """Exclude thought text and reject thought-only responses."""
        parts = [types.Part(text=SECRET, thought=True),
                 types.Part(text=json.dumps(quiz_data()))]
        response = sdk_response(parts=parts)
        self.assertEqual(utils.parse_gemini_quiz(response), quiz_data())
        self.check_response(sdk_response(parts=[types.Part(
            text=SECRET, thought=True)]))

    def test_nontext_and_mixed_payloads(self):
        """Reject nontext payloads even when mixed with valid quiz text."""
        payloads = [types.Part(inline_data=types.Blob(data=b'fake',
                                                    mime_type='image/png')),
                    types.Part(function_call=types.FunctionCall(name='fake')),
                    types.Part(file_data=types.FileData(file_uri='fake'))]
        for part in payloads:
            for parts in ([part], [types.Part(text=json.dumps(quiz_data())),
                                  part]):
                self.check_response(sdk_response(parts=parts), INVALID)

    def test_malformed_and_duplicate_json(self):
        """Reject malformed JSON and duplicate keys at both levels."""
        for text in ('{', 'not json', '{} trailing', '{"title":1,"title":2}',
                     '{"questions":[{"answer":1,"answer":2}]}'):
            self.check_response(sdk_response(text), INVALID)

    def test_invalid_structure(self):
        """Reject incomplete, non-object and extra-field quiz payloads."""
        for data in ({}, [], {'title': SECRET}, quiz_data() | {'extra': 1}):
            self.check_response(sdk_response(json.dumps(data)), INVALID)

    def test_card23_semantic_validation(self):
        """Apply answer, option uniqueness and text safety validation."""
        for field, value in (('answer', 'absent'),
                             ('question_options', ['x'] * 4),
                             ('question_title', '<b>unsafe</b>')):
            data = quiz_data()
            data['questions'][0][field] = value
            self.check_response(sdk_response(json.dumps(data)), INVALID)

    def test_expected_decode_failures(self):
        """Map expected decoding failures to the safe invalid error."""
        failures = (json.JSONDecodeError(SECRET, SECRET, 0),
                    SDKValidationError.from_exception_data('fake', []),
                    errors.UnknownApiResponseError(SECRET), RecursionError())
        for failure in failures:
            self.client.models.generate_content.side_effect = failure
            self.assert_safe(INVALID)

    def test_response_extraction_decode_failure(self):
        """Sanitize text extraction decode errors and close the client."""
        with patch.object(types.GenerateContentResponse, '_get_text',
                          side_effect=json.JSONDecodeError(SECRET, SECRET, 0)):
            self.assert_safe(INVALID)
        self.client.__exit__.assert_called_once()

    def test_response_extraction_programming_error(self):
        """Propagate extraction programming errors and close the client."""
        with patch.object(types.GenerateContentResponse, '_get_text',
                          side_effect=AttributeError(SECRET)):
            with self.assertRaisesRegex(AttributeError, SECRET):
                self.generate()
        self.client.__exit__.assert_called_once()


class FailureTests(GeminiCase):
    """E: exact safe messages using installed exception types."""

    def test_http_statuses(self):
        """Map each HTTP status to its exact safe public error."""
        messages = {
            401: 'Gemini authentication or permission failure.',
            403: 'Gemini authentication or permission failure.',
            404: 'Gemini model unavailable.',
            408: 'Gemini service temporarily unavailable.',
            429: 'Gemini quota or rate limit exceeded.',
            **dict.fromkeys((500, 502, 503, 504, 599),
                            'Gemini service temporarily unavailable.'),
            400: 'Gemini request rejected.', 418: 'Gemini request rejected.',
        }
        for code, message in messages.items():
            self.client.models.generate_content.side_effect = api_error(code)
            self.assert_safe(message)

    def test_network_failures(self):
        """Map supported network exceptions to the safe network error."""
        for failure in (httpx2.TimeoutException(SECRET),
                        httpx2.ConnectError(SECRET), TransportError(SECRET),
                        OSError(SECRET)):
            self.client.models.generate_content.side_effect = failure
            self.assert_safe(NETWORK)

    def test_programming_errors_propagate(self):
        """Propagate request programming errors unchanged."""
        for error in (TypeError, AttributeError, RuntimeError, ValueError):
            self.client.models.generate_content.side_effect = error(SECRET)
            with self.assertRaisesRegex(error, SECRET):
                self.generate()

    def test_unknown_response_hierarchy(self):
        """Handle unknown responses outside the APIError hierarchy."""
        self.assertFalse(issubclass(errors.UnknownApiResponseError,
                                   errors.APIError))
        self.client.models.generate_content.side_effect = (
            errors.UnknownApiResponseError(SECRET))
        self.assert_safe(INVALID)

    def test_generic_api_error(self):
        """Map other API errors to the safe request rejection message."""
        self.client.models.generate_content.side_effect = errors.APIError(
            302, {'error': {'message': SECRET}})
        self.assert_safe('Gemini request rejected.')


class RetryPolicyTests(GeminiCase):
    """F: real installed retry policy, isolated from HTTP transport."""

    def run_policy(self, outcomes):
        """Apply the installed SDK retry policy without sleeping or HTTP."""
        kwargs = _api_client.retry_args(
            utils.build_gemini_http_options().retry_options)
        retry = tenacity.Retrying(**kwargs, sleep=lambda seconds: None)
        attempt = Mock(side_effect=outcomes)
        self.client.models.generate_content.side_effect = (
            lambda **kwargs: retry(attempt))
        return attempt

    def test_first_attempt(self):
        """Return successful content after exactly one retry attempt."""
        attempt = self.run_policy([sdk_response()])
        self.assertEqual(self.generate(), quiz_data())
        self.assertEqual(attempt.call_count, 1)

    def test_temporary_503_recovers(self):
        """Recover from one 503 within a single generation call."""
        attempt = self.run_policy([api_error(503), sdk_response()])
        self.assertEqual(self.generate(), quiz_data())
        self.assertEqual(attempt.call_count, 2)
        self.client.models.generate_content.assert_called_once()

    def test_three_attempt_exhaustion(self):
        """Stop retrying after three attempts and return a safe error."""
        attempt = self.run_policy([api_error(503) for _ in range(4)])
        self.assert_safe('Gemini service temporarily unavailable.')
        self.assertEqual(attempt.call_count, 3)
        self.client.models.generate_content.assert_called_once()

    def test_transient_transport_recovery(self):
        """Recover from transient transport errors on the next attempt."""
        for failure in (httpx2.ConnectError(SECRET),
                        httpx2.ReadTimeout(SECRET), TransportError(SECRET)):
            attempt = self.run_policy([failure, sdk_response()])
            self.assertEqual(self.generate(), quiz_data())
            self.assertEqual(attempt.call_count, 2)

    def test_auth_transport_exhaustion(self):
        """Map exhausted authentication transport retries to a safe error."""
        attempt = self.run_policy([TransportError(SECRET) for _ in range(4)])
        self.assert_safe(NETWORK)
        self.assertEqual(attempt.call_count, 3)

    def test_nonretryable_statuses(self):
        """Fail immediately for nonretryable HTTP statuses."""
        for code in (400, 401, 403, 404, 429):
            attempt = self.run_policy([api_error(code), sdk_response()])
            with self.assertRaises(utils.GeminiIntegrationError):
                self.generate()
            self.assertEqual(attempt.call_count, 1)


class LifecycleTests(GeminiCase):
    """G: context cleanup and SimpleTestCase's database prohibition."""

    def test_success_cleanup(self):
        """Exit the client context without exception details on success."""
        self.generate()
        self.client.__exit__.assert_called_once_with(None, None, None)

    def test_request_failure_cleanup(self):
        """Pass the request API error to client context cleanup."""
        self.client.models.generate_content.side_effect = api_error(503)
        self.assert_safe('Gemini service temporarily unavailable.')
        args = self.client.__exit__.call_args.args
        self.assertTrue(issubclass(args[0], errors.APIError))

    def test_response_failure_cleanup(self):
        """Close the client after response validation failures."""
        for response in (types.GenerateContentResponse(), sdk_response('{')):
            self.client.__exit__.reset_mock()
            self.client.models.generate_content.return_value = response
            with self.assertRaises(utils.GeminiIntegrationError):
                self.generate()
            self.client.__exit__.assert_called_once()

    def test_expected_cleanup_failure(self):
        """Map expected cleanup failures to the safe network error."""
        self.client.__exit__.side_effect = OSError(SECRET)
        self.assert_safe(NETWORK)

    def test_unexpected_cleanup_failure(self):
        """Propagate unexpected cleanup programming errors."""
        self.client.__exit__.side_effect = TypeError(SECRET)
        with self.assertRaisesRegex(TypeError, SECRET):
            self.generate()

    def test_cleanup_replaces_previous_failure(self):
        """Preserve the exception chain when cleanup replaces a failure."""
        self.client.models.generate_content.side_effect = api_error(401)
        cleanup = OSError(SECRET)
        self.client.__exit__.side_effect = cleanup
        with self.assertRaises(utils.GeminiIntegrationError) as caught:
            self.generate()
        self.assertEqual(str(caught.exception), NETWORK)
        self.assertIs(caught.exception.__context__, cleanup)
        self.assertIsInstance(cleanup.__context__, errors.APIError)

    def test_database_access_prohibited(self):
        """Generate successfully while database access is prohibited."""
        self.assertEqual(self.databases, set())
        self.assertEqual(self.generate(), quiz_data())


class LoggingTests(GeminiCase):
    """H: context-local filtering with complete logger-state restoration."""

    def setUp(self):
        """Capture logger state and collect diagnostics with cleanup."""
        super().setUp()
        self.records = []
        for name in LOGGERS:
            logger = logging.getLogger(name)
            state = (logger.filters[:], logger.handlers[:], logger.level,
                     logger.propagate, logger.disabled)
            self.addCleanup(self.restore_logger, logger, state)
            handler = logging.Handler()
            handler.emit = self.records.append
            logger.handlers = [handler]
            logger.setLevel(logging.DEBUG)
            logger.propagate = False
            logger.disabled = False

    def restore_logger(self, logger, state):
        """Restore every captured logger attribute after the test."""
        (logger.filters, logger.handlers, logger.level,
         logger.propagate, logger.disabled) = state

    def emit_sensitive(self):
        """Emit sensitive diagnostic text through every protected logger."""
        for name in LOGGERS:
            logging.getLogger(name).warning(SECRET)

    def test_logs_suppressed_during_whole_operation(self):
        """Suppress sensitive logs during construction, request and cleanup."""
        self.factory.side_effect = lambda **kwargs: (
            self.emit_sensitive() or self.client)
        self.client.models.generate_content.side_effect = (
            lambda **kwargs: self.emit_sensitive() or sdk_response())
        self.client.__exit__.side_effect = lambda *args: self.emit_sensitive()
        self.generate()
        self.assertEqual(self.records, [])

    def test_response_processing_protected(self):
        """Suppress sensitive logs while parsing the response."""
        original = utils.parse_gemini_quiz
        with patch.object(utils, 'parse_gemini_quiz', side_effect=lambda r:
                          self.emit_sensitive() or original(r)):
            self.generate()
        self.assertEqual(self.records, [])

    def test_outside_logs_available_after_success(self):
        """Restore outside logging and clear the operation context."""
        self.generate()
        self.emit_sensitive()
        self.assertEqual(len(self.records), len(LOGGERS))
        self.assertFalse(utils._gemini_operation_active.get())

    def test_context_restored_after_failure(self):
        """Restore outside logging after a handled request failure."""
        self.client.models.generate_content.side_effect = OSError(SECRET)
        self.assert_safe(NETWORK)
        self.emit_sensitive()
        self.assertEqual(len(self.records), len(LOGGERS))
        self.assertFalse(utils._gemini_operation_active.get())

    def test_nested_contexts(self):
        """Keep nested protection active until the outer context exits."""
        with utils.protect_gemini_transport_logs():
            with utils.protect_gemini_transport_logs():
                self.emit_sensitive()
            self.emit_sensitive()
            self.assertTrue(utils._gemini_operation_active.get())
        self.assertEqual(self.records, [])
        self.assertFalse(utils._gemini_operation_active.get())

    def test_repeated_calls_do_not_duplicate_filters(self):
        """Keep exactly one transport filter after repeated operations."""
        for _ in range(3):
            self.generate()
        for name in LOGGERS:
            filters = logging.getLogger(name).filters
            self.assertEqual(filters.count(utils._gemini_transport_filter), 1)

    def test_independent_context_logs_preserved(self):
        """Preserve independent context logs during a protected operation."""
        with utils.protect_gemini_transport_logs():
            Context().run(self.emit_sensitive)
            self.emit_sensitive()
        self.assertEqual(len(self.records), len(LOGGERS))

    def test_cleanup_failure_restores_context(self):
        """Restore context and outside logging after cleanup failure."""
        self.client.__exit__.side_effect = OSError(SECRET)
        self.assert_safe(NETWORK)
        self.assertFalse(utils._gemini_operation_active.get())
        self.emit_sensitive()
        self.assertEqual(len(self.records), len(LOGGERS))

    def test_real_sdk_retry_diagnostics_suppressed(self):
        """Suppress real SDK retry diagnostics during successful recovery."""
        kwargs = _api_client.retry_args(
            utils.build_gemini_http_options().retry_options)
        retry = tenacity.Retrying(**kwargs, sleep=lambda seconds: None)
        attempt = Mock(side_effect=[api_error(503), sdk_response()])
        self.client.models.generate_content.side_effect = (
            lambda **kwargs: retry(attempt))
        self.assertEqual(self.generate(), quiz_data())
        self.assertEqual(attempt.call_count, 2)
        self.assertEqual(self.records, [])

    def test_direct_factory_protection_ends_after_construction(self):
        """Allow outside logging after direct client construction."""
        utils.create_gemini_client()
        self.emit_sensitive()
        self.assertEqual(len(self.records), len(LOGGERS))

    def test_programming_failure_restores_context(self):
        """Restore context and logging after a propagated programming error."""
        self.client.models.generate_content.side_effect = TypeError(SECRET)
        with self.assertRaisesRegex(TypeError, SECRET):
            self.generate()
        self.assertFalse(utils._gemini_operation_active.get())
        self.emit_sensitive()
        self.assertEqual(len(self.records), len(LOGGERS))
