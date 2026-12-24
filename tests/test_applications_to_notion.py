import csv
from datetime import date
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests

from skillfreq.io.applications_to_notion import import_applications


SOURCE_ID = '12345678-1234-1234-1234-123456789abc'
JOB = dict(id='00042', applied=' TrUe ', title='Engineer, Data', source='https://jobs.test/42',
           company='Acme', location='Denver, CO', source_site='linkedin', fit_quality='good_fit',
           description='SQL and "data"\npipelines')


def response(data, status=200):
    return Mock(status_code=status, headers={}, json=Mock(return_value=data))


def schema():
    properties = {name: {'type': kind} for name, kind in [
        ('Job ID', 'rich_text'), ('Job Title', 'title'), ('Company', 'rich_text'),
        ('Location', 'rich_text'), ('Job URL', 'url'), ('Date Applied', 'date')]}
    for name, kind, value in [('Stage', 'status', 'Applied'), ('Source', 'select', 'linkedin'),
                              ('Fit Quality', 'select', 'good_fit')]:
        properties[name] = {'type': kind, kind: {'options': [{'name': value, 'id': 'opt-' + value}]}}
    return response({'properties': properties})


def existing(job_id='', url=None):
    return {'properties': {'Job ID': {'rich_text': [{'plain_text': job_id}]},
                           'Job URL': {'url': url}, 'Stage': {'status': {'name': 'Final Interview'}},
                           'Next Action': {'rich_text': [{'plain_text': 'Private reminder'}]}}}


def query(*pages, cursor=None):
    return response({'results': pages, 'has_more': bool(cursor), 'next_cursor': cursor})


class NotionImportTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'jobs-applications.csv'
        self.enterContext(patch.dict(os.environ, NOTION_TOKEN='test-only', NOTION_DATA_SOURCE_ID=SOURCE_ID))
        self.enterContext(patch('skillfreq.io.applications_to_notion.load_dotenv'))
        self.stdout = self.enterContext(patch('sys.stdout', new_callable=io.StringIO))
        self.stderr = self.enterContext(patch('sys.stderr', new_callable=io.StringIO))
        session = self.enterContext(patch('requests.Session')).return_value.__enter__.return_value
        self.request = session.request
        self.request.side_effect = [schema(), query(), response({'id': 'created'})]

    def write(self, *rows):
        with self.path.open('w', encoding='utf-8-sig', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)

    def test_filter_duplicates_mapping_and_long_description(self):
        text = JOB['description'] + '🚀' * 16000
        self.write(dict(JOB, applied='FALSE'), dict(JOB, description=text),
                   dict(JOB, source='https://example.com/also-42'),
                   dict(JOB, id='other', source='http://www.Jobs.TEST/42/?utm_source=mail#apply'),
                   dict(JOB, id='no', applied='yes', source='https://jobs.test/2'))
        counts = import_applications(self.path, date_applied=date(2026, 12, 22))
        self.assertEqual(counts, {'skipped': 2, 'duplicate': 2, 'imported': 1})
        self.assertEqual(self.request.call_count, 3)
        self.assertEqual(self.request.call_args.args, ('POST', 'https://api.notion.com/v1/pages'))
        page = self.request.call_args.kwargs['json']
        self.assertEqual(page['parent']['data_source_id'], SOURCE_ID)
        props = page['properties']
        for name, key in [('Company', 'company'), ('Location', 'location'), ('Job ID', 'id'), ('Job Title', 'title')]:
            kind = 'title' if key == 'title' else 'rich_text'
            self.assertEqual(props[name][kind][0]['text']['content'], JOB[key])
        self.assertEqual(props['Job URL'], {'url': JOB['source']})
        self.assertEqual(props['Source'], {'select': {'id': 'opt-linkedin'}})
        self.assertEqual(props['Fit Quality'], {'select': {'id': 'opt-good_fit'}})
        self.assertEqual(props['Stage'], {'status': {'id': 'opt-Applied'}})
        self.assertEqual(props['Date Applied'], {'date': {'start': '2026-12-22'}})
        self.assertEqual([b['heading_2']['rich_text'][0]['text']['content'] for b in page['children'][::2]],
                         ['Job Description', 'Company Notes', 'Interview Notes', 'Questions'])
        spans = page['children'][1]['paragraph']['rich_text']
        self.assertLessEqual(len(spans), 100)
        self.assertTrue(all(len(s['text']['content'].encode('utf-16-le')) <= 4000 for s in spans))
        self.assertEqual(''.join(s['text']['content'] for s in spans), text)

    def test_existing_id_or_url_and_unmarked_alias_across_pages(self):
        self.write(JOB, dict(JOB, id='two', source='https://linkedin.com/jobs/view/job-title-123'),
                   dict(JOB, id='old', applied='FALSE', source='https://jobs.test/3'),
                   dict(JOB, id='new', source='https://jobs.test/3'))
        self.request.side_effect = [schema(), query(existing('00042'), cursor='next'),
                                    query(existing(url='https://www.linkedin.com/jobs/view/123/?trk=ref'),
                                          existing('old'))]
        self.assertEqual(import_applications(self.path), {'duplicate': 3, 'skipped': 1})
        self.assertEqual(self.request.call_args.kwargs['json']['start_cursor'], 'next')
        self.assertEqual([(c.args[0], c.args[1].split('/v1/')[1]) for c in self.request.call_args_list],
                         [('GET', f'data_sources/{SOURCE_ID}'), ('POST', f'data_sources/{SOURCE_ID}/query'),
                          ('POST', f'data_sources/{SOURCE_ID}/query')])

    def test_missing_optional_fields_and_safe_rerun(self):
        self.write(dict(id='123', applied='TRUE', title='Developer', source=''))
        self.assertEqual(import_applications(self.path), {'imported': 1})
        self.assertEqual(set(self.request.call_args.kwargs['json']['properties']), {'Job Title', 'Job ID', 'Stage'})
        self.request.side_effect = [schema(), query(existing('123'))]
        self.assertEqual(import_applications(self.path), {'duplicate': 1})
        self.assertEqual(self.request.call_count, 5)

    def test_row_dates_override_cli_and_cli_overrides_filename(self):
        self.path = self.path.with_name('results-12-22-26-applications.csv')
        self.write(dict(JOB, date_applied=' 2026-12-24 '),
                   dict(JOB, id='other', source='', date_applied='  '))
        self.request.side_effect = [schema(), query(), response({'id': 'a'}), response({'id': 'b'})]
        counts = import_applications(self.path, date_applied=date(2026, 12, 23), date_from_filename=True)
        self.assertEqual(counts, {'imported': 2})
        dates = [c.kwargs['json']['properties']['Date Applied']['date']['start']
                 for c in self.request.call_args_list[2:]]
        self.assertEqual(dates, ['2026-12-24', '2026-12-23'])

    def test_filename_formats_and_legacy_csv(self):
        for filename, expected in [('results-12-22-26', '2026-12-22'),
                                   ('results-2-9-2026', '2026-02-09'),
                                   ('results-2028-02-29', '2028-02-29'),
                                   ('results-db-2026-12-06_10-11-12-228284', '2026-12-06')]:
            with self.subTest(filename=filename):
                self.path = self.path.with_name(filename + '-applications.csv')
                self.write(JOB)
                self.request.side_effect = [schema(), query(), response({'id': 'created'})]
                self.assertEqual(import_applications(self.path, date_from_filename=True), {'imported': 1})
                props = self.request.call_args.kwargs['json']['properties']
                self.assertEqual(props['Date Applied'], {'date': {'start': expected}})

    def test_filename_opt_in_and_confirmed_duplicate_dates(self):
        self.path = self.path.with_name('results-12-22-26-applications.csv')
        self.write(dict(JOB, applied='FALSE', date_applied='bad'), dict(JOB, date_applied=''),
                   dict(JOB, date_applied='12/24/2026'), dict(JOB, date_applied='2026-12-24'),
                   dict(JOB, id='other', source='', date_applied=''))
        self.request.side_effect = [schema(), query(), response({'id': 'a'}), response({'id': 'b'})]
        counts = import_applications(self.path)
        self.assertEqual(counts, {'imported': 2, 'duplicate': 2, 'skipped': 1})
        first, second = [c.kwargs['json']['properties'] for c in self.request.call_args_list[2:]]
        self.assertEqual(first['Date Applied']['date']['start'], '2026-12-24')
        self.assertNotIn('Date Applied', second)

    def test_invalid_and_conflicting_confirmed_dates_stop_before_writes(self):
        for second in [dict(JOB, date_applied='2026-12-23'),
                       dict(JOB, id='other', source='', date_applied='2026-02-29')]:
            with self.subTest(second=second):
                self.write(dict(JOB, date_applied='2026-12-24'), second)
                self.assertEqual(import_applications(self.path, date_applied=date(2026, 12, 22))['failed'], 1)
        self.request.assert_not_called()

    def test_bad_filename_only_matters_when_needed_and_never_partially_imports(self):
        for name in ['undated', 'results-02-30-26', 'results-12-20-26-12-21-26']:
            with self.subTest(name=name):
                self.path = self.path.with_name(name + '-applications.csv')
                self.write(dict(JOB, date_applied='2026-12-24'), dict(JOB, id='two', source='', date_applied=''))
                self.request.reset_mock()
                self.request.side_effect = [schema(), query()]
                self.assertEqual(import_applications(self.path, date_from_filename=True), {'failed': 1})
                self.assertEqual(self.request.call_count, 2)

    def test_existing_application_never_gets_a_date_update(self):
        self.write(dict(JOB, date_applied='2026-12-24'))
        self.request.side_effect = [schema(), query(existing('00042'))]
        self.assertEqual(import_applications(self.path, date_from_filename=True), {'duplicate': 1})
        self.assertEqual(self.request.call_count, 2)

    def test_cli_filename_dry_run(self):
        from skillfreq.cli import main
        self.path = self.path.with_name('results-12-22-26-applications.csv')
        self.write(dict(JOB, date_applied=''), dict(JOB, id='other', source='', date_applied='2026-12-24'))
        args = ['skillfreq', 'import-notion', '--input', str(self.path), '--date-from-filename', '--dry-run']
        with patch('skillfreq.cli.CommandDiagnostics'), patch('sys.argv', args):
            main()
        self.assertIn('Date Applied: 2026-12-22', self.stdout.getvalue())
        self.assertIn('Date Applied: 2026-12-24', self.stdout.getvalue())
        self.assertEqual(self.request.call_count, 2)

    def test_dry_run_preserves_distinct_indeed_jobs(self):
        url = 'https://www.indeed.com/viewjob?jk='
        self.write(dict(JOB, id='', source=url+'first'), dict(JOB, id='', source=url+'second'),
                   dict(JOB, id='', source=url+'first&from=share'))
        counts = import_applications(self.path, dry_run=True)
        self.assertEqual(counts, {'duplicate': 1, 'would_import': 2})
        self.assertEqual(self.request.call_count, 2)
        self.assertIn('imported=0 skipped=0 duplicate=1 failed=0 would_import=2', self.stdout.getvalue())

    def test_no_token_only_allows_offline_preview(self):
        self.write(JOB)
        del os.environ['NOTION_TOKEN']
        self.assertEqual(import_applications(self.path, dry_run=True), {'would_import': 1})
        self.assertIn('CSV-only', self.stdout.getvalue())
        self.assertEqual(import_applications(self.path), {'failed': 1})
        self.request.assert_not_called()

    def test_unconfirmed_rows_need_no_connection(self):
        self.write(*(dict(JOB, applied=flag) for flag in ('False', '', '1', 'apply_now')))
        self.assertEqual(import_applications(self.path), {'skipped': 4})
        self.request.assert_not_called()

    def test_cli_dry_run_and_failure_exit(self):
        from skillfreq.cli import main
        self.write(JOB)
        args = ['skillfreq', 'import-notion', '--input', str(self.path), '--date-applied', '2026-12-22']
        with patch('skillfreq.cli.CommandDiagnostics'), patch('sys.argv', args + ['--dry-run']):
            main()
        self.assertIn('Date Applied: 2026-12-22', self.stdout.getvalue())
        self.assertEqual(self.request.call_count, 2)
        self.request.side_effect = [schema(), query(), response({}, 400)]
        with patch('skillfreq.cli.CommandDiagnostics'), patch('sys.argv', args), self.assertRaises(SystemExit) as exc:
            main()
        self.assertEqual(exc.exception.code, 1)
        self.assertIn('HTTP 400', self.stderr.getvalue())

    def test_bad_csv_never_starts_import(self):
        valid = 'id,applied,title,source\n42,TRUE,Engineer,https://jobs.test/42\n'
        for text in ['', 'id,title\n', 'id,applied,title,source,id\n', 'id,applied,title,source,grade_json\n',
                     valid+'a,TRUE\n', valid+'a,TRUE,title,,extra\n', valid+'"oops\n',
                     valid+',TRUE,No key,\n', valid+'a,TRUE,title,not-a-url\n']:
            with self.subTest(text=text):
                self.path.write_text(text, encoding='utf-8')
                self.assertEqual(import_applications(self.path)['failed'], 1)
        self.request.assert_not_called()

    def test_failed_or_incomplete_scan_prevents_writes(self):
        self.write(JOB)
        for failure in [response({}, 403), response({'request_status': {'type': 'incomplete'}}),
                        requests.Timeout(), response({})]:
            self.request.reset_mock()
            self.request.side_effect = [schema(), query(cursor='next'), failure]
            self.assertEqual(import_applications(self.path), {'failed': 1})
            self.assertEqual(self.request.call_count, 3)

    def test_create_timeout_is_not_retried_and_unknown_options_cannot_change_schema(self):
        self.write(JOB, dict(JOB, id='other', source='', source_site='new-board'),
                   dict(JOB, id='last', source=''))
        self.request.side_effect = [schema(), query(), requests.Timeout('test-only'), response({'id': 'last'})]
        self.assertEqual(import_applications(self.path), {'failed': 2, 'imported': 1})
        self.assertEqual(self.request.call_count, 4)
        self.assertNotIn('test-only', self.stderr.getvalue())

    def test_rate_limit_retry(self):
        self.write(JOB)
        limited = response({}, 429)
        limited.headers['Retry-After'] = '3'
        self.request.side_effect = [schema(), limited, query(), response({'id': 'created'})]
        with patch('time.sleep') as sleep:
            self.assertEqual(import_applications(self.path), {'imported': 1})
        sleep.assert_called_once_with(3)
