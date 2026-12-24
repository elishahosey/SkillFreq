import argparse
import csv
from datetime import date, datetime
from pathlib import Path
from .pipeline import run_links,fetch_links,create_file,extract_links,grade_csv,grade_database
from .skills.jds.extract import process_all_jobs
from .skills.extract import extract_jd_skills
from collections import Counter
from rich.console import Console
from .diagnostics import CommandDiagnostics
from .resume_router import route_resumes_for_csv
from .io.excel_to_postgres import (
    import_skillfreq_batch,
    load_csv_folder_to_postgres,
    load_excel_to_postgres,
)
from .io.job_skills_to_postgres import refresh_job_skills
try:
    import truststore
    truststore.inject_into_ssl()  # optional SSL fix for some platforms
except ImportError:
    truststore = None

import sys
timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
skills_filename = f"extracted_skills_{timestamp}.txt"

def count_titles(csv_path: Path, title_col: str = "title") -> None:
    counts: Counter[str] = Counter()

    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None:
            raise ValueError(f"{csv_path} does not appear to have a header row")
        if title_col not in reader.fieldnames:
            available = ", ".join(reader.fieldnames)
            raise ValueError(f"Column '{title_col}' not found. Available columns: {available}")

        for row in reader:
            title = " ".join((row.get(title_col) or "").split())
            if title:
                counts[title] += 1

    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(["title", "count"])
    for title, count in counts.most_common():
        writer.writerow([title, count])

def main() -> None:
    parser = argparse.ArgumentParser(prog="skillfreq")
    parser.add_argument(
        "--db-connect-timeout",
        type=int,
        default=10,
        metavar="SECONDS",
        help="Maximum PostgreSQL connection wait (default: 10)",
    )
    parser.add_argument(
        "--db-statement-timeout",
        type=int,
        default=120,
        metavar="SECONDS",
        help="Maximum PostgreSQL statement duration (default: 120)",
    )
    parser.add_argument(
        "--db-lock-timeout",
        type=int,
        default=10,
        metavar="SECONDS",
        help="Maximum PostgreSQL lock wait (default: 10)",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    
    resume_suggest = sub.add_parser("suggest", help="Used to compare skills from JD vs resume/profile yaml")
    resume_suggest.add_argument("--jds", required=True,help="Enter the folder of JDs")
    resume_suggest.add_argument("--out", default="data/outputs/suggestions.csv", help="CSV output path for suggestions")

    route = sub.add_parser("route", help="Recommend the best resume variant for each JD row in a CSV")
    route.add_argument("--input", required=True, help="Path to input CSV with title/JD columns")
    route.add_argument("--out", default="data/outputs/routed_jobs.csv", help="CSV output path with resume routing columns")
    route.add_argument("--roles", default="configs/roles.yml", help="Path to roles.yml")
    route.add_argument("--title-col", default="", help="Title column name in the CSV (optional)")
    route.add_argument("--jd-col", default="description", help="JD text column name in the CSV")

    titles = sub.add_parser("titles", aliases=["count-titles"], help="Count job titles in a CSV")
    titles.add_argument("filename", help="Path to the CSV file")
    titles.add_argument("--title-col", default="title", help="Title column name in the CSV")

    excel_load = sub.add_parser("excel-load", help="Load an Excel sheet or CSV file into a PostgreSQL table")
    excel_source = excel_load.add_mutually_exclusive_group()
    excel_source.add_argument("--excel", help="Path to a .csv, .xlsx, .xls, or .xlsm file")
    excel_source.add_argument(
        "--folder",
        default="import",
        help="Folder whose CSV files should be loaded recursively (default: .\\import)",
    )
    excel_load.add_argument("--table", required=True, help="Destination table, e.g. jobs or staging.jobs")
    excel_load.add_argument("--sheet", default=0, help="Sheet name or zero-based sheet index")
    excel_load.add_argument("--schema", default="public", help="Default schema when --table omits one")
    excel_load.add_argument("--log-file", default="", help="Optional path for the Excel load log file")
    excel_load.add_argument(
        "--mode",
        choices=["append", "replace", "upsert"],
        default="append",
        help="How to write rows into the destination table",
    )
    excel_load.add_argument(
        "--primary-key",
        nargs="*",
        default=[],
        help="Normalized column name(s) used for upsert conflicts",
    )

    notion = sub.add_parser('import-notion', help='Create confirmed applications in the Notion tracker')
    notion.add_argument('--input', type=Path, required=True, help='Edited *-applications.csv')
    notion.add_argument('--date-applied', '--application-date', type=date.fromisoformat, metavar='YYYY-MM-DD',
                        help='Fallback for new applications without a date_applied value')
    notion.add_argument('--date-from-filename', action='store_true',
                        help='Use the filename date only when the row and --date-applied supply no date')
    notion.add_argument('--dry-run', action='store_true', help='Preview without creating any pages')

    import_batch = sub.add_parser("import-batch", help="Import JobSpy, SkillFreq, and AI review outputs into PostgreSQL")
    import_batch.add_argument("--jobs-csv", required=True, help="Path to JobSpy jobs CSV")
    import_batch.add_argument("--scores-csv", required=True, help="Path to SkillFreq results CSV")
    import_batch.add_argument("--review-xlsx", default="", help="Optional AI review workbook")
    import_batch.add_argument("--review-sheet", default="Base", help="Review workbook sheet to import")
    import_batch.add_argument("--batch-id", required=True, help="Stable batch id, e.g. 2026-06-18")
    import_batch.add_argument("--batch-mode", choices=["append", "replace"], default="append")
    import_batch.add_argument("--scoring-version", default="unknown")
    import_batch.add_argument("--rules-version", default="unknown")
    import_batch.add_argument("--cleaning-version", default="unknown")
    import_batch.add_argument("--run-name", default="")
    import_batch.add_argument("--run-notes", default="")
    import_batch.add_argument("--log-file", default="", help="Optional path for the import log file")

    refresh_skills = sub.add_parser(
        "refresh-job-skills",
        help="Rebuild normalized job skills and prevalence data from public.clean_jobs",
    )
    refresh_skills.add_argument(
        "--taxonomy", default="configs/market_skills.yml", help="Canonical market skill taxonomy"
    )
    refresh_skills.add_argument(
        "--schema-sql", default="db/job_skills.sql", help="Job-skill schema SQL"
    )
    refresh_skills.add_argument(
        "--since-days",
        type=int,
        help="Only process jobs posted within this many days",
    )
    refresh_skills.add_argument(
        "--limit",
        type=int,
        help="Process at most this many newest jobs (useful for development)",
    )

    extract_skills = sub.add_parser("extract", help="Used to extract skills from resume and update your profile yaml")
    extract_skills.add_argument("--file", required=True,help="Enter the filename of the resume, including the file extension")

    fetch = sub.add_parser("fetch", help="Fetch and process job links and append to links.txt")
    fetch.add_argument("--input", required=True, help="Path to input CSV with job links (e.g. from joblist.py)")
    fetch.add_argument("--output", default="links.txt", help="Path to output links.txt")
    
    run = sub.add_parser("run", help="Run SkillFreq on a list of job links")
    run.add_argument("--input", required=True, help="Path to links.txt")
    run.add_argument("--skills", default="configs/skills.yml", help="Path to skills.yml")
    run.add_argument("--weights", default="configs/weights.yml", help="Path to weights.yml")
    run.add_argument("--out", default="data/outputs/results.csv", help="CSV output path")
    run.add_argument("--min-score", type=float, default=0.0, help="Filter out jobs below score (0..1)")
    run.add_argument("--no-scrape", action="store_true", help="Treat input lines as raw text instead of URLs")
    run.add_argument("--profile", default="configs/profile.yml", help="Path to profile.yml")
    run.add_argument('--nlp-diagnostics', action='store_true', help='Write supplemental noun-phrase diagnostics; never alters taxonomy')
    run.add_argument('--offline-grading', action='store_true', help='Grade without PostgreSQL market data')
    run.add_argument('--persist-grades', action='store_true', help='Append grades and configuration to PostgreSQL skill_scores')
    grade_parser = sub.add_parser('grade-csv', help='Deterministically grade an existing job CSV')
    grade_parser.add_argument('--input', required=True)
    grade_parser.add_argument('--out', help='Output CSV path (default: a new timestamped file in data/outputs)')
    grade_parser.add_argument('--profile', default='configs/profile.yml')
    grade_parser.add_argument('--offline-grading', action='store_true')
    grade_parser.add_argument('--persist-grades', action='store_true')
    grade_db_parser = sub.add_parser('grade', aliases=['grade-db'], help='Grade stored PostgreSQL jobs using current market data; optionally select a CSV')
    grade_db_parser.add_argument('--input', help='Optional job CSV instead of PostgreSQL jobs; still uses current market data')
    grade_db_parser.add_argument('--since-days', type=int, default=90, help='Posting-date lookback (default: 90 days)')
    grade_db_parser.add_argument('--limit', type=int, help='Grade at most this many newest jobs')
    grade_db_parser.add_argument('--out', help='Output CSV path (default: a new timestamped file in data/outputs)')
    grade_db_parser.add_argument('--profile', default='configs/profile.yml')
    grade_db_parser.add_argument('--offline-grading', action='store_true', help='Skip market data; database jobs still require PostgreSQL unless --input is supplied')
    grade_db_parser.add_argument('--persist-grades', action='store_true', help='Append grading history to PostgreSQL skill_scores')
    policy_report = sub.add_parser('policy-report', help='Inspect policy dependencies and static quality findings')
    policy_report.add_argument('--out', default='docs/generated/policy-observability.md')
    policy_report.add_argument('--input-context', choices=['db', 'csv', 'unknown'], default='db',
                               help='Input contract used for reachability notes (default: db)')
    impact_parser = sub.add_parser('policy-impact', help='Show possible downstream effects of a policy rule')
    impact_parser.add_argument('--rule', default=None, help='Rule id; omit to list all rules')
    impact_parser.add_argument('--out', default='docs/generated/policy-impact.md')
    trace_parser = sub.add_parser('trace-job', help='Render one job using the production grader event ledger')
    trace_parser.add_argument('--input', required=True, help='CSV containing the job')
    trace_parser.add_argument('--id', required=True, help='Job id to trace')
    trace_parser.add_argument('--out', default='docs/generated/job-trace.md')
    trace_parser.add_argument('--profile', default='configs/profile.yml')
    trace_parser.add_argument('--offline-grading', action='store_true')
    args = parser.parse_args()
    if args.cmd in ('grade', 'grade-db', 'grade-csv'):
        if args.cmd != 'grade-csv' and args.input and (args.since_days != 90 or args.limit is not None):
            parser.error('--since-days and --limit select database jobs; omit them when using --input')
        if args.out is None:
            source = 'csv' if args.input else 'db'
            args.out = f'data/outputs/results-{source}-{datetime.now():%Y-%m-%d_%H-%M-%S-%f}.csv'

    for timeout_name in (
        "db_connect_timeout",
        "db_statement_timeout",
        "db_lock_timeout",
    ):
        if getattr(args, timeout_name) <= 0:
            parser.error(f"--{timeout_name.replace('_', '-')} must be greater than zero")

    diagnostics = CommandDiagnostics(args.cmd)
    diagnostics.install()

    for optional_positive_name in ("since_days", "limit"):
        value = getattr(args, optional_positive_name, None)
        if value is not None and value <= 0:
            parser.error(f"--{optional_positive_name.replace('_', '-')} must be greater than zero")

    extract_skills.set_defaults(command="extract")
    fetch.set_defaults(command="fetch")
    run.set_defaults(command="run")
    resume_suggest.set_defaults(command="suggest")
    route.set_defaults(command="route")
    titles.set_defaults(command="titles")
    excel_load.set_defaults(command="excel-load")
    import_batch.set_defaults(command="import-batch")
    refresh_skills.set_defaults(command="refresh-job-skills")
    
    if args.cmd == 'grade-csv' or (args.cmd in ('grade', 'grade-db') and args.input):
        from .score.grading import GradingContext
        results = grade_csv(Path(args.input), Path(args.out),
                            context=GradingContext.load(profile_path=Path(args.profile)),
                            use_market_data=not args.offline_grading, persist_grades=args.persist_grades)
        print(f'Graded {len(results)} jobs: {args.out}')
    elif args.cmd in ('grade', 'grade-db'):
        from .score.grading import GradingContext
        results = grade_database(Path(args.out), since_days=args.since_days, limit=args.limit,
                                 context=GradingContext.load(profile_path=Path(args.profile)),
                                 use_market_data=not args.offline_grading, persist_grades=args.persist_grades,
                                 on_progress=diagnostics.phase, connect_timeout=args.db_connect_timeout,
                                 statement_timeout=args.db_statement_timeout, lock_timeout=args.db_lock_timeout)
        print(f'Graded {len(results)} PostgreSQL jobs: {args.out}')
        if not results:
            print(f'No jobs posted within {args.since_days} days in public.clean_jobs; output contains headers only.')
    elif args.cmd == 'policy-report':
        from .policy_diagnostics import write_policy_report
        report = write_policy_report(Path(args.out), input_context=args.input_context)
        print(f"Wrote policy report ({len(report['issues'])} findings): {args.out}")
    elif args.cmd == 'policy-impact':
        from .policy_diagnostics import render_impact
        from .score.grading import GradingContext
        output = Path(args.out)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(render_impact(GradingContext.load(), args.rule), encoding='utf-8')
        print(f"Wrote policy impact report: {args.out}")
    elif args.cmd == 'trace-job':
        from .policy_diagnostics import trace_csv
        from .score.grading import GradingContext
        context = GradingContext.load(profile_path=Path(args.profile))
        from .pipeline import grading_market
        prevalence, market = grading_market(context, use_market_data=not args.offline_grading)
        trace_csv(Path(args.input), args.id, Path(args.out), context=context,
                  prevalence=prevalence, market_context=market)
        print(f"Wrote deterministic trace: {args.out}")
    elif args.cmd == "fetch":
        diagnostics.phase("Reading job links")
        fetch_links(
            input_path=Path(args.input),
            output_path=Path(args.output)
        )

    elif args.cmd == "run":
        diagnostics.phase("Running the scoring pipeline")
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)

        jdParsedObject = run_links(
                        input_path=Path(args.input),
                        skills_path=Path(args.skills),
                        weight_path=Path(args.weights),
                        out_csv_path=out_path,
                        min_score=args.min_score,
                        no_scrape=args.no_scrape,
                        profile_path=Path(args.profile),
                        use_market_data=not args.offline_grading, persist_grades=args.persist_grades
                    )
        
        if args.nlp_diagnostics:
            # Supplemental phrases are not canonical skills or grading evidence.
            extracted_skills = extract_jd_skills(jdParsedObject)
            #flatten before creating file
            flatten_skills = [item for sublist in extracted_skills for item in sublist]
            counts_skills = Counter(flatten_skills)
            output = "\n".join(f"{skill},{count}" for skill, count in counts_skills.most_common())
            create_file(skills_filename, output)
    
    elif args.cmd == "extract":
        diagnostics.phase("Extracting resume signals")
        extract_links(
            file_path=args.file
        )
    elif args.cmd == "suggest":
        diagnostics.phase("Comparing job descriptions with profile signals")
        process_all_jobs(
            jd_folder= Path(args.jds), 
            skills_path= Path("configs/skills.yml")
         )
    elif args.cmd == "route":
        diagnostics.phase("Routing jobs to resume variants")
        routed_df = route_resumes_for_csv(
            input_csv=Path(args.input),
            out_csv=Path(args.out),
            roles_path=Path(args.roles),
            title_col=args.title_col,
            jd_col=args.jd_col,
        )
        print(f"Wrote {len(routed_df)} routed rows to {args.out}")
    elif args.cmd in {"titles", "count-titles"}:
        diagnostics.phase("Counting job titles")
        count_titles(
            csv_path=Path(args.filename),
            title_col=args.title_col,
        )
    elif args.cmd == "excel-load":
        diagnostics.phase("Loading tabular data into PostgreSQL")
        sheet: str | int = args.sheet
        if isinstance(sheet, str) and sheet.isdigit():
            sheet = int(sheet)

        if args.excel:
            result = load_excel_to_postgres(
                excel_path=Path(args.excel),
                table_name=args.table,
                sheet_name=sheet,
                mode=args.mode,
                primary_key=args.primary_key,
                schema=args.schema,
                log_file=Path(args.log_file) if args.log_file else None,
                connect_timeout=args.db_connect_timeout,
                statement_timeout=args.db_statement_timeout,
                lock_timeout=args.db_lock_timeout,
            )
            print(f"Loaded {result.rows} rows into {result.table} ({result.mode})")
            print("Columns:", ", ".join(result.columns))
        else:
            result = load_csv_folder_to_postgres(
                folder_path=Path(args.folder),
                table_name=args.table,
                mode=args.mode,
                primary_key=args.primary_key,
                schema=args.schema,
                log_file=Path(args.log_file) if args.log_file else None,
                connect_timeout=args.db_connect_timeout,
                statement_timeout=args.db_statement_timeout,
                lock_timeout=args.db_lock_timeout,
            )
            print(f"Loaded {result.rows} rows from {result.files} CSV files into {result.table} ({result.mode})")
        if result.log_file:
            print(f"Log file: {result.log_file}")
    elif args.cmd == 'import-notion':
        from .io.applications_to_notion import import_applications
        counts = import_applications(args.input, date_applied=args.date_applied,
                                     date_from_filename=args.date_from_filename, dry_run=args.dry_run)
        if counts['failed']:
            diagnostics.fail(RuntimeError('Notion import failed. See the summary above.'))
            raise SystemExit(1)
    elif args.cmd == "import-batch":
        diagnostics.phase("Importing the analysis batch into PostgreSQL")
        result = import_skillfreq_batch(
            jobs_csv=Path(args.jobs_csv),
            scores_csv=Path(args.scores_csv),
            review_xlsx=Path(args.review_xlsx) if args.review_xlsx else None,
            review_sheet=args.review_sheet,
            batch_id=args.batch_id,
            batch_mode=args.batch_mode,
            scoring_version=args.scoring_version,
            rules_version=args.rules_version,
            cleaning_version=args.cleaning_version,
            run_name=args.run_name or None,
            run_notes=args.run_notes or None,
            log_file=Path(args.log_file) if args.log_file else None,
            connect_timeout=args.db_connect_timeout,
            statement_timeout=args.db_statement_timeout,
            lock_timeout=args.db_lock_timeout,
        )
        print(f"Imported batch {result.batch_id}")
        print(f"Raw jobs: {result.raw_jobs}")
        print(f"Skill scores: {result.skill_scores}")
        print(f"Calibration results: {result.calibration_results}")
        if result.calibration_run_id:
            print(f"Calibration run id: {result.calibration_run_id}")
        if result.log_file:
            print(f"Log file: {result.log_file}")
    elif args.cmd == "refresh-job-skills":
        console = Console()
        with console.status(
            "[bold cyan]Starting job-skill refresh...[/bold cyan]",
            spinner="dots",
        ) as status:
            result = refresh_job_skills(
                taxonomy_path=Path(args.taxonomy),
                schema_path=Path(args.schema_sql),
                on_progress=lambda message: status.update(
                    f"[bold cyan]{message}...[/bold cyan]"
                ),
                connect_timeout=args.db_connect_timeout,
                statement_timeout=args.db_statement_timeout,
                lock_timeout=args.db_lock_timeout,
                since_days=args.since_days,
                limit=args.limit,
            )
        console.print(
            "[bold green]Done.[/bold green] "
            f"Processed {result.jobs_processed} clean jobs and wrote "
            f"{result.skill_rows_written} normalized job-skill rows "
            f"(taxonomy {result.taxonomy_version})"
        )
    diagnostics.complete()
        
        
if __name__ == "__main__":
    main()
