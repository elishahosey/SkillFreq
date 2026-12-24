"""Opt-in live smoke test; never imported by normal unittest discovery."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from skillfreq.local_reviewer import DEFAULT_MODEL, DEFAULT_TIMEOUT, build_review_context, review_if_requested
from skillfreq.score.grading import DeterministicGrade, GradingContext, grade_job


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, help='JSON job with title/description; optional saved grade_json or deterministic_grade')
    parser.add_argument('--output', type=Path, help='Write a separate JSON audit artifact (refuses overwrite)')
    parser.add_argument('--model', default=DEFAULT_MODEL)
    parser.add_argument('--timeout', type=float, default=DEFAULT_TIMEOUT)
    args = parser.parse_args()
    if args.output and args.output.exists():
        parser.error('Choose a new output path; preserve existing audit artifacts.')
    job = json.loads(args.input.read_text(encoding='utf-8')) if args.input else {
        'id': 'local-review-smoke',
        'title': 'Data Engineer / Backend Engineer',
        'description': 'Build ETL data pipelines and FastAPI microservices using PostgreSQL, SQLAlchemy and Docker.',
    }
    saved = job.get('deterministic_grade') or job.get('grade_json')
    if isinstance(saved, str):
        saved = json.loads(saved)
    grade = DeterministicGrade(**saved) if saved else grade_job(job, GradingContext.load())
    attempt = review_if_requested(job, grade, enabled=True, model=args.model, timeout=args.timeout)
    payload = dict(job=job, deterministic_grade=grade.to_dict(),
                   review_context=build_review_context(job, grade), ai_review=attempt.model_dump())
    rendered = json.dumps(payload, indent=2, ensure_ascii=False)
    if args.output:
        with args.output.open('x', encoding='utf-8') as stream:
            stream.write(rendered + '\n')
        print(json.dumps(dict(output=str(args.output), ai_review=attempt.model_dump()), indent=2))
    else:
        print(rendered)
    # A skipped case did not prove the live path works.
    return 0 if attempt.status == 'succeeded' else 1


if __name__ == '__main__':
    raise SystemExit(main())
