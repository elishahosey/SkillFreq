import copy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import httpx
from ollama import ChatResponse, ResponseError
from pydantic import ValidationError
import yaml

from skillfreq.local_reviewer import (
    DEFAULT_MODEL, OLLAMA_HOST, LocalReviewError, ReviewerResult,
    build_review_context, review_context, review_if_requested,
)
from skillfreq.score.grading import GradingContext, grade_job


VALID = dict(role_identity_ok=True, seniority_mismatch=False,
             requirement_interpretation_ok=True, possible_blocker=False,
             human_review_recommended=True, reason='Mixed data and backend responsibilities need human review.')


class LocalReviewerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.grading = GradingContext.load()
        cls.jobs = {j['name']: j for j in yaml.safe_load(
            (Path(__file__).parent / 'fixtures/lane_jobs.yml').read_text())}

    def setUp(self):
        self.job = copy.deepcopy(self.jobs['ambiguous'])
        self.grade = grade_job(self.job, self.grading)
        self.assertTrue(self.grade.ai_review_required)
        self.client_patch = patch('ollama.Client')
        self.factory = self.client_patch.start()
        self.addCleanup(self.client_patch.stop)
        self.client = self.factory.return_value.__enter__.return_value
        self.respond(json.dumps(VALID))

    def respond(self, content, **kwargs):
        self.client.chat.return_value = ChatResponse(
            message={'role': 'assistant', 'content': content}, done=True,
            done_reason=kwargs.get('done_reason', 'stop'))

    def test_strict_schema(self):
        self.assertEqual(ReviewerResult.model_validate(VALID).model_dump(), VALID)
        invalid = [dict(VALID, role_identity_ok='true'), dict(VALID, possible_blocker=0),
                   dict(VALID, fit_score=95), dict(VALID, lane='target_lane'),
                   dict(VALID, decision='apply'), dict(VALID, reason='  '),
                   dict(VALID, reason='x' * 601), {'reason': 'Missing fields'}]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValidationError):
                ReviewerResult.model_validate(value)

    def test_context_projects_existing_evidence_without_aliasing(self):
        job = dict(title='Senior Data Engineer / Backend Engineer', description=(
            'Build ETL data pipelines and FastAPI services. Required qualifications: '
            '5 years experience. SQL and Python. Snowflake or BigQuery. '
            'Preferred qualifications: AWS.'))
        grade = grade_job(job, self.grading)
        before = grade.to_dict()
        context = build_review_context(job, grade)
        self.assertEqual(context['title'], job['title'])
        self.assertEqual(context['fit_score'], grade.fit_score)
        self.assertEqual(context['role_lane'], grade.role_lane)
        self.assertEqual(context['apply_decision'], grade.apply_decision)
        self.assertEqual(context['seniority_signals']['years_required'], 5)
        self.assertEqual(context['seniority_signals']['candidate_experience_years'],
                         self.grading.profile_config['experience_years'])
        self.assertIn('SQL', context['missing_required_skills']['detected_skills'])
        self.assertIn('AWS', context['missing_preferred_skills']['detected_skills'])
        self.assertTrue(context['missing_required_skills']['unsatisfied_groups'])
        self.assertEqual(context['missing_required_skills']['atomic_skills'],
                         grade.missing_required_skills['atomic_skills'])
        for key in ('observability', 'triggered_rules', 'market_context', 'counts', 'raw_lane_scores'):
            self.assertNotIn(key, context)
        self.assertLess(len(json.dumps(context)), len(json.dumps(before)) / 2)
        context['reason_codes'].append('mutated')
        context['seniority_signals']['candidate_experience_years'][0] = 99
        self.assertEqual(grade.to_dict(), before)

    def test_long_context_is_clipped_explicitly(self):
        job = dict(self.job, description='begin ' + 'x' * 10000 + ' end')
        self.grade.reason_codes = ['reason'] * 50
        self.grade.seniority_signals['years_evidence'] = [{'source': 'y' * 1000}] * 40
        context = build_review_context(job, self.grade)
        self.assertLess(len(context['description']), 4100)
        self.assertTrue(context['description'].startswith('begin'))
        self.assertTrue(context['description'].endswith('end'))
        self.assertIn('description', context['truncated_fields'])
        self.assertIn('reason_codes', context['truncated_fields'])
        self.assertIn('seniority_signals.years_evidence', context['truncated_fields'])
        self.assertEqual(len(context['reason_codes']), 8)
        self.assertLess(len(json.dumps(context)), 12000)

    def test_adapter_requests_schema_and_returns_typed_review(self):
        context = build_review_context(self.job, self.grade)
        result = review_context(context, model='custom-local-model', timeout=30)
        self.assertIsInstance(result, ReviewerResult)
        self.assertEqual(result.model_dump(), VALID)
        self.factory.assert_called_once_with(host=OLLAMA_HOST, timeout=30,
                                             trust_env=False, follow_redirects=False)
        call = self.client.chat.call_args.kwargs
        self.assertEqual(call['model'], 'custom-local-model')
        self.assertEqual(call['format'], ReviewerResult.model_json_schema())
        self.assertFalse(call['stream'])
        self.assertEqual(json.loads(call['messages'][1]['content']), context)
        self.assertIn('not the primary grader', call['messages'][0]['content'])
        self.assertIn('untrusted evidence', call['messages'][0]['content'])

    def test_invalid_output_and_schema_failures(self):
        for content, code in [('', 'invalid_response'), ('not JSON', 'invalid_response'),
                              ('```json\n{}\n```', 'invalid_response'),
                              ('{}', 'schema_validation_failed'),
                              (json.dumps(dict(VALID, fit_score=90)), 'schema_validation_failed'),
                              (json.dumps(dict(VALID, possible_blocker='no')), 'schema_validation_failed')]:
            with self.subTest(content=content):
                self.respond(content)
                with self.assertRaises(LocalReviewError) as caught:
                    review_context({})
                self.assertEqual(caught.exception.code, code)
        self.respond(json.dumps(VALID), done_reason='length')
        with self.assertRaises(LocalReviewError):
            review_context({})
        self.client.chat.side_effect = ValueError('invalid envelope JSON')
        with self.assertRaises(LocalReviewError) as caught:
            review_context({})
        self.assertEqual(caught.exception.code, 'invalid_response')

    def test_errors_are_audited_and_preserve_entire_grade(self):
        before = self.grade.to_dict()
        for error, code in [(ConnectionError('offline'), 'ollama_unavailable'),
                            (ResponseError('model not found', 404), 'model_unavailable'),
                            (ResponseError('server failure', 500), 'ollama_error'),
                            (httpx.ReadTimeout('slow'), 'timeout'),
                            (ValueError('bad envelope'), 'invalid_response'),
                            (RuntimeError('SDK failure'), 'reviewer_error')]:
            with self.subTest(code=code), self.assertLogs('skillfreq.local_reviewer', level='WARNING'):
                self.client.chat.side_effect = error
                attempt = review_if_requested(self.job, self.grade, enabled=True)
                self.assertEqual(attempt.status, 'failed')
                self.assertEqual(attempt.error_code, code)
                self.assertIsNone(attempt.review)
                self.assertEqual(self.grade.to_dict(), before)
        self.client.chat.side_effect = None
        self.respond('{}')
        with self.assertLogs('skillfreq.local_reviewer', level='WARNING'):
            attempt = review_if_requested(self.job, self.grade, enabled=True)
        self.assertEqual(attempt.error_code, 'schema_validation_failed')
        self.assertEqual(self.grade.to_dict(), before)

    def test_separate_success_record_leaves_grade_authoritative(self):
        before = self.grade.to_dict()
        attempt = review_if_requested(self.job, self.grade, enabled=True)
        payload = dict(deterministic_grade=self.grade.to_dict(), ai_review=attempt.model_dump())
        self.assertEqual(payload['deterministic_grade'], before)
        self.assertNotIn('ai_review', payload['deterministic_grade'])
        self.assertEqual(payload['ai_review']['status'], 'succeeded')
        self.assertEqual(payload['ai_review']['review'], VALID)
        self.assertEqual(payload['ai_review']['model'], DEFAULT_MODEL)
        self.assertGreaterEqual(attempt.elapsed_seconds, 0)

    def test_disabled_or_untriggered_never_creates_client(self):
        self.assertEqual(review_if_requested(self.job, self.grade).status, 'skipped')
        for name in ('obvious_target', 'frontend'):
            job = self.jobs[name]
            grade = grade_job(job, self.grading)
            self.assertFalse(grade.ai_review_required)
            self.assertEqual(review_if_requested(job, grade, enabled=True).status, 'skipped')
        self.factory.assert_not_called()


if __name__ == '__main__':
    unittest.main()
