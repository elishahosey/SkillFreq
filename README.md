# SkillFreq

SkillFreq turns scraped job descriptions into evidence for what to apply to, skip,
and learn next. It is a personal Python CLI built around my job search, profile,
and resume variants.

```text
Scrape jobs → Job CSV → Deterministic grading → Review results → Apply or learn
                             ↑
                Optional PostgreSQL market data
```

**Start with the [workflow guide](docs/workflow.md)** for the complete process,
from JobSpy scraping through grading, market analysis, review and saved history.

## What it produces

- A role lane and an apply decision for each job.
- Separate fit and learning scores, plus explainable confidence.
- Matched technologies, broader capabilities, requirement gaps and rule evidence.
- A results CSV and versioned configuration snapshot.
- Optional PostgreSQL market prevalence and grading history.

Explicit terminology is matched deterministically. Atomic technologies stay
separate from broader fit concepts. AI review is requested only for ambiguity;
SkillFreq does not call AI automatically.

An opt-in [local Ollama reviewer](docs/local-reviewer.md) can provide a structured
second opinion on flagged jobs while leaving the deterministic grade unchanged.

## Quick start

With jobs imported and market data refreshed, run:

```powershell
python -m skillfreq.cli grade
```

This grades stored jobs from the last 90 days using current market data and prints
the automatically generated output path. Optionally use `--input jobs.csv` for a
specific job file or `--out results.csv` to choose the output filename.

1. [Set up the Python environment](docs/commands.md#setup).
2. [Grade stored PostgreSQL jobs from a VS Code task](docs/commands.md#grade-jobs-from-postgresql),
   or [grade a CSV](docs/commands.md#grade-a-csv).
3. Open `*-applications.csv` in Excel to review jobs and mark applications.
   Keep the full results CSV and its `.grading.yml` snapshot together.

Offline grading requires no database. Follow the [workflow guide](docs/workflow.md)
to add market data, scrape URLs or save history. Use the
[command reference](docs/commands.md) for copyable commands and options.

## Import confirmed applications into Notion

After submitting an application, mark `applied` as `TRUE` in the
`*-applications.csv` review file. Enter the actual submission date in
`date_applied` if known and save as CSV UTF-8. New exports leave this column
blank. Older files without it still work. The importer ignores case and
surrounding spaces in `applied`. It never uses `apply_decision` as confirmation.

1. Create an internal connection in the [Notion Developer portal](https://www.notion.so/my-integrations).
   Enable [Read content and Insert content](https://developers.notion.com/reference/capabilities).
   Leave Update content disabled.
2. Give the connection access to **Job Application Tracker** through **Add
   connections** on the database or the portal's **Content access** tab.
3. Set these environment variables in your shell or the project's gitignored
   `.env`. Use the tracker's **data source ID**. Keep the token private and
   never commit it.

```dotenv
NOTION_TOKEN=<internal connection secret>
NOTION_DATA_SOURCE_ID=<tracker data source UUID>
```

With the SkillFreq environment active, preview the import first.

```powershell
$reviews = "data/outputs/results-12-22-26-applications.csv"
python -m skillfreq.cli import-notion --input $reviews --dry-run
```

With both variables set, this checks the tracker and previews new pages without
writing. A **CSV-only** preview means credentials are missing and existing pages
were not checked.

### Choose the application date

For each new page, SkillFreq uses the first available date in this order.

1. The confirmed row's `date_applied` value. Use `YYYY-MM-DD`. US-style Excel
   dates such as `12/24/2026` also work.
2. The batch default supplied with `--date-applied YYYY-MM-DD`.
3. The date in the filename, only when you pass `--date-from-filename`.
4. If none applies, **Date Applied** stays empty.

Only use the filename when it reflects the submission date. SkillFreq reads
`12-22-26`, `12-22-2026` and `2026-12-22` as December 22, 2026. Two-digit years
mean 2000–2099. Timestamped names such as
`results-db-2026-12-22_10-11-12-228284-applications.csv` also work.

```powershell
# Preview dates from individual rows only
python -m skillfreq.cli import-notion --input $reviews --dry-run

# Use December 24 for confirmed rows with a blank date
python -m skillfreq.cli import-notion --input $reviews --date-applied 2026-12-24 --dry-run

# Use December 22 from the example filename for rows with a blank date
python -m skillfreq.cli import-notion --input $reviews --date-from-filename --dry-run
```

Remove `--dry-run` from the chosen command to create pages. A confirmed row
with an invalid date, conflicting dates across confirmed copies, or a required
filename date that is missing, ambiguous or invalid stops the run before any
pages are created. Rerunning the importer never fills in dates on existing pages.

The CSV needs `id`, `applied`, `title` and `source` headers. Each confirmed row
needs a title and at least one of Job ID or Job URL. A match on either ID or
normalized URL groups duplicates. Any confirmed copy can supply the date.
The first confirmed row supplies the remaining values.
New pages start at **Applied** and include the description and space for notes
and questions. Missing optional fields stay empty. Unknown Source or Fit Quality
options produce an error without changing the tracker schema.

Run one import at a time. Existing pages are always skipped, including on reruns.
The summary counts unconfirmed rows as `skipped`, extra confirmed copies and
tracker matches as `duplicate`, and previews as `would_import`. A failure returns
a nonzero exit code. After a timeout, check the tracker and preview again before
retrying. The importer never edits existing dates, stages, follow-ups or notes.

## Configuration

Start with `configs/profile.yml` for your strengths and growth priorities.
`market_skills.yml` owns atomic technologies; `skills.yml` owns broader capability
concepts. Role rules, requirements and scoring settings live in the other YAML
files under `configs/`.

## Documentation

- [Change career policy through configuration](docs/career-policy.md)
- [Edit local profile and policy YAML with Streamlit](docs/config-editor.md)
- [90-day calibration comparison](docs/calibration-comparison.md)
- [Manual calibration review UI](docs/calibration-review.md)
- [Focused domain calibration: integration, ecosystems and databases](docs/domain-calibration-comparison.md)
- [Ecosystem concentration policy and comparison](docs/ecosystem-policy.md)
- [Usage workflow: scraped jobs to results](docs/workflow.md)
- [Command reference](docs/commands.md)
- [Grading architecture, configuration and migrations](docs/deterministic-grading.md)
- [Preserve the audit trail and reproduce a grading run](docs/grading-reproduction.md)
- [Save runnable graders and compare OLD/NEW on refreshed data](docs/grading-snapshots.md)
- [Example grades with full evidence](docs/grading-examples.yml)
- [Representative grading comparisons](docs/grading-comparison.md)
- [Historical job comparison](docs/grading-historical-sample.md)

Local Python is the main workflow; Docker usage is covered in the command reference.
