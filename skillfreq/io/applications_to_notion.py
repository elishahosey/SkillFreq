"""Create confirmed applications. No updates to pages or tracker properties."""
import csv
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import date
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import UUID

import requests
from dotenv import load_dotenv


def _url_key(url):
    parts = urlsplit(url)
    if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username:
        raise ValueError('Expected an HTTP(S) job URL')
    host = parts.hostname.removeprefix('www.')
    if parts.port and parts.port != (443 if parts.scheme == 'https' else 80):
        host += f':{parts.port}'
    path = parts.path.rstrip('/')
    query = parse_qsl(parts.query, keep_blank_values=True)
    # Keep job-specific parameters. Indeed postings often differ only by jk.
    if host == 'indeed.com' and dict(query).get('jk'):
        return host + '/viewjob?' + urlencode({'jk': dict(query)['jk']})
    if host == 'linkedin.com' or host.endswith('.linkedin.com'):
        match = re.fullmatch(r'/jobs/view/(?:.*-)?(\d+)', path)
        if match:
            return 'linkedin.com/jobs/view/' + match[1]
    tracking = {'ref', 'refid', 'trackingid', 'trk', 'gclid', 'fbclid', 'gh_src', 'source'}
    keep = sorted((k, v) for k, v in query
                  if k.lower() not in tracking and not k.lower().startswith('utm_'))
    return host + path + ('?' + urlencode(keep) if keep else '')


def _keys(job_id, url):
    keys = set()
    if job_id.strip():
        keys.add(('id', job_id.strip()))
    if url.strip():
        keys.add(('url', _url_key(url.strip())))
    return keys


def _application_date(value):
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        return date.fromisoformat(value)
    # Excel may save an ISO date as M/D/YYYY. Dated exports use M-D-YY.
    match = re.fullmatch(r'(\d{1,2})([/-])(\d{1,2})\2(\d{2}|\d{4})', value)
    if not match:
        raise ValueError('Expected YYYY-MM-DD or M/D/YYYY')
    month, _, day, year = match.groups()
    if len(year) == 2:
        year = '20' + year
    return date(int(year), int(month), int(day))


def _filename_date(path):
    # Remove the clock portion of SkillFreq's YYYY-MM-DD_HH-MM-SS-ffffff suffix.
    stem = re.sub(r'(?<=\d{4}-\d{2}-\d{2})_\d{2}-\d{2}-\d{2}(?:-\d{6})?(?!\d)', '', path.stem)
    dates = re.findall(r'(?<!\d)(?:\d{4}-\d{2}-\d{2}|\d{1,2}-\d{1,2}-(?:\d{4}|\d{2}))(?!\d)', stem)
    if len(dates) != 1:
        raise ValueError(f'Expected one filename date in {path.name}. Supply --date-applied YYYY-MM-DD instead.')
    try:
        return _application_date(dates[0])
    except ValueError as exc:
        raise ValueError(f'Invalid filename date: {dates[0]}') from exc


def _read_csv(path, counts):
    # Keep every ID/URL association, even if only a later copy is marked TRUE.
    links = defaultdict(set)
    dates = defaultdict(set)
    confirmed = []
    with path.open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream, strict=True)
        fields = reader.fieldnames or []
        if (not {'id', 'applied', 'title', 'source'} <= set(fields) or 'grade_json' in fields
                or len(fields) != len(set(fields)) or '' in fields):
            raise ValueError('Expected application-review CSV with unique headers including id, applied, title, source')
        for raw in reader:
            if None in raw or None in raw.values():
                raise ValueError(f'Wrong column count at line {reader.line_num}')
            row = {key: value.strip() for key, value in raw.items()}
            applied = row['applied'].casefold() == 'true'
            try:
                keys = _keys(row['id'], row['source'])
            except ValueError as exc:
                if applied:
                    raise ValueError(f'Invalid job URL at line {reader.line_num}') from exc
                keys = set()
            for key in keys:
                links[key].update(keys)
            if not applied:
                counts['skipped'] += 1
            elif not keys or not row['title']:
                raise ValueError(f'Confirmed job needs a title and ID or URL at line {reader.line_num}')
            else:
                if row.get('date_applied'):
                    try:
                        applied_on = _application_date(row['date_applied'])
                    except ValueError as exc:
                        raise ValueError(f'Invalid date_applied at line {reader.line_num}. Use YYYY-MM-DD.') from exc
                    for key in keys:
                        dates[key].add(applied_on)
                confirmed.append((row, keys))

    candidates = []
    seen = set()
    for row, keys in confirmed:
        if keys & seen:
            counts['duplicate'] += 1
            continue
        # Follow transitive aliases before testing the group against Notion.
        pending = list(keys)
        while pending:
            extra = links[pending.pop()] - keys
            pending.extend(extra)
            keys.update(extra)
        seen.update(keys)
        row_dates = set().union(*(dates[key] for key in keys))
        if len(row_dates) > 1:
            raise ValueError(f"Conflicting date_applied values for {row['id'] or row['source']}")
        candidates.append((row, keys, next(iter(row_dates), None)))
    return candidates


def _request(session, method, endpoint, payload=None):
    for attempt in range(3):
        try:
            response = session.request(method, 'https://api.notion.com/v1/' + endpoint,
                                       json=payload, timeout=30, allow_redirects=False)
        except requests.RequestException as exc:
            # Never repeat an ambiguous create or expose headers in diagnostics.
            raise RuntimeError(f'Notion {type(exc).__name__}. Check the tracker before retrying.') from None
        if response.status_code in (429, 529) and attempt < 2:
            time.sleep(int(response.headers.get('Retry-After', 2 ** attempt)))
            continue
        if not 200 <= response.status_code < 300:
            raise RuntimeError(f'Notion {method} {endpoint} returned HTTP {response.status_code}')
        return response.json()


def _tracker(session, source_id):
    endpoint = f'data_sources/{source_id}'
    properties = _request(session, 'GET', endpoint)['properties']
    options = {}
    types = {'Stage': 'status', 'Fit Quality': 'select', 'Source': 'select', 'Job Title': 'title',
             'Job ID': 'rich_text', 'Company': 'rich_text', 'Location': 'rich_text', 'Job URL': 'url',
             'Date Applied': 'date'}
    for name, kind in types.items():
        if properties.get(name, {}).get('type') != kind:
            raise ValueError(f'Expected tracker property {name} of type {kind}')
        if kind not in ('status', 'select'):
            continue
        options[name] = {o['name'].casefold(): o['id'] for o in properties[name][kind]['options']}

    existing = set()
    query = {'page_size': 100, 'result_type': 'page'}
    while True:
        data = _request(session, 'POST', endpoint + '/query', query.copy())
        if data.get('request_status', {}).get('type', 'complete') != 'complete':
            raise RuntimeError('Incomplete Notion results. Cannot safely check duplicates.')
        for page in data['results']:
            props = page['properties']
            job_id = ''.join(t['plain_text'] for t in props['Job ID']['rich_text'])
            existing.update(_keys(job_id, props['Job URL']['url'] or ''))
        if data['has_more'] is False:
            return options, existing
        if not data['next_cursor'] or data['next_cursor'] == query.get('start_cursor'):
            raise RuntimeError('Invalid Notion pagination cursor')
        query['start_cursor'] = data['next_cursor']


def _text(value):
    # Up to 2,000 UTF-16 units per span, including non-BMP characters.
    return [{'type': 'text', 'text': {'content': value[i:i+1000]}} for i in range(0, len(value), 1000)]


def _page(row, source_id, date_applied, options):
    props = {'Job Title': {'title': _text(row['title'])}}
    for key, name in [('id', 'Job ID'), ('company', 'Company'), ('location', 'Location')]:
        if row.get(key):
            props[name] = {'rich_text': _text(row[key])}
    if row['source']:
        if len(row['source']) > 2000:
            raise ValueError('Job URL exceeds the Notion limit')
        props['Job URL'] = {'url': row['source']}
    if date_applied:
        props['Date Applied'] = {'date': {'start': date_applied.isoformat()}}
    for name, value in [('Stage', 'Applied'), ('Source', row.get('source_site')),
                        ('Fit Quality', row.get('fit_quality'))]:
        if not value:
            continue
        kind = 'status' if name == 'Stage' else 'select'
        # Only IDs can be sent live. A new select name could change the schema.
        if options is not None:
            option = options[name].get(value.casefold())
            if not option:
                raise ValueError(f'Unknown tracker option for {name}: {value}')
            props[name] = {kind: {'id': option}}

    children = []
    for heading in ('Job Description', 'Company Notes', 'Interview Notes', 'Questions'):
        children.append({'object': 'block', 'type': 'heading_2', 'heading_2': {'rich_text': _text(heading)}})
        content = row.get('description', '') if heading == 'Job Description' else ''
        children.append({'object': 'block', 'type': 'paragraph', 'paragraph': {'rich_text': _text(content)}})
    page = {'parent': {'type': 'data_source_id', 'data_source_id': source_id},
            'properties': props, 'children': children}
    if len(json.dumps(page)) > 500_000 or any(len(v) > 100_000 for v in row.values()):
        raise ValueError('Application exceeds Notion request limits')
    return page


def import_applications(path, *, date_applied=None, date_from_filename=False, dry_run=False):
    """Validate the whole file and read the whole tracker before creating pages."""
    counts = Counter()
    errors = (OSError, csv.Error, ValueError, RuntimeError, KeyError, TypeError, AttributeError)
    try:
        candidates = _read_csv(path, counts)
        load_dotenv()
        token = os.getenv('NOTION_TOKEN', '').strip()
        source_id = os.getenv('NOTION_DATA_SOURCE_ID', '').strip()
        options, existing = None, set()
        with requests.Session() as session:
            if not candidates:
                print('No confirmed applications in this CSV.')
            elif token and source_id:
                source_id = str(UUID(source_id))
                session.headers.update({'Authorization': f'Bearer {token}', 'Notion-Version': '2026-12-01'})
                options, existing = _tracker(session, source_id)
            elif dry_run:
                print('CSV-only dry run. Notion credentials missing. Existing pages and options unchecked.')
            else:
                raise ValueError('Set NOTION_TOKEN and NOTION_DATA_SOURCE_ID in your environment or .env')
            # Resolve every needed date before creating the first page.
            pending = []
            fallback = date_applied
            for row, keys, row_date in candidates:
                if existing & keys:
                    counts['duplicate'] += 1
                    continue
                if not row_date and not fallback and date_from_filename:
                    fallback = _filename_date(path)
                pending.append((row, row_date or fallback))
            for row, applied_on in pending:
                label = f"{row['id']} {row['title']}"
                try:
                    page = _page(row, source_id, applied_on, options)
                    if dry_run:
                        print(f'Would import: {label} (Date Applied: {applied_on or "empty"})')
                        counts['would_import'] += 1
                    else:
                        created = _request(session, 'POST', 'pages', page)
                        if not created.get('id'):
                            raise RuntimeError('No page ID returned. Check the tracker before retrying.')
                        counts['imported'] += 1
                except errors as exc:
                    counts['failed'] += 1
                    print(f'Failed {label}: {exc}', file=sys.stderr)
    except errors as exc:
        counts['failed'] += 1
        print(f'Import stopped: {exc}', file=sys.stderr)
    fields = ['imported', 'skipped', 'duplicate', 'failed']
    if dry_run:
        fields.append('would_import')
    print(' '.join(f'{name}={counts[name]}' for name in fields))
    return counts
