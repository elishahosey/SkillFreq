# SkillFreq workflow: from scraped jobs to results

Use this guide for daily grading and for comparing changes to the grader.
For the scoring rules and implementation,
see [deterministic grading](deterministic-grading.md).
For a browsable list of commands and options, use the [command reference](commands.md).
The [grading snapshot guide](grading-snapshots.md) contains the detailed save,
market-capture and comparison commands.

```mermaid
flowchart TD
    A[Scrape jobs with JobSpy] --> B[Job CSV with descriptions]
    B --> C[Grade the CSV]
    B --> D[Import jobs into PostgreSQL]
    D --> K[Grade stored jobs with grade-db]
    K --> F
    D --> E[Refresh canonical skills and market prevalence]
    E -->|Market data for learning scores| C
    E -->|Market data for learning scores| K
    C --> F[Results CSV and configuration snapshot]
    F --> G[Review apply decisions and rule evidence]
    G --> H[Choose resume and apply]
    F --> I[Optional grading history in PostgreSQL]
    G --> J[Optional AI adjudication for ambiguous jobs]
```

**Normal workflow: import jobs → refresh market data → grade → review.**
Direct CSV grading is also available. AI is optional and does not run automatically.

## Start with jobs already in PostgreSQL

Run `python -m skillfreq.cli grade`, or choose
**Terminal → Run Task → Grade DB Jobs - Last 90 Days** in VS Code.
It reads deduplicated titles and descriptions from `public.clean_jobs`, grades them
with your current profile and rules, and creates a timestamped results CSV,
an `-applications.csv` review copy and a `.grading.yml` snapshot under
`data/outputs/`. The terminal prints the full results path.

The window uses posting date. No input CSV or new scrape is needed. The DB view
does not expose search-lane metadata, so the grader leaves that context blank and
evaluates the actual posting. Existing market prevalence supplies learning context
when available; this task does not refresh prevalence or save grading history by
default. See [DB grading options](commands.md#grade-jobs-from-postgresql).

## 1. Prepare your environment

Run SkillFreq commands from the SkillFreq repository root. These examples use
PowerShell and assume the separate JobSpy repository is next to SkillFreq.

For an existing installation:

```powershell
.\.venv-skillfreq\Scripts\Activate.ps1
python -m skillfreq.cli --help
```

For a new Python environment:

```powershell
python -m venv .venv-skillfreq
.\.venv-skillfreq\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

If you will scrape job pages through SkillFreq, install its browser dependency:

```powershell
python -m playwright install chromium
```

JobSpy scraping uses your JobSpy installation/environment. It is a separate step
from grading with SkillFreq.

Before grading, check [profile.yml](../configs/profile.yml): it describes your
current capabilities, any explicit atomic skill strengths, and growth priorities.
You do not need PostgreSQL to grade an existing CSV offline.

## 2. Scrape jobs and keep the CSV

Use your normal JobSpy scraper for the day's search. In the existing sibling
JobSpy repository, this small test command retrieves one job:

```powershell
Push-Location ..\JobSpy
python scrape_one_job.py --term "data engineer" --location "Texas"
.\move_to_import.ps1 -Execute
Pop-Location
```

The test scraper writes `jobs-M-D-YY.csv`. The move helper moves matching dated
CSVs into SkillFreq's `import` folder; it can move more than the one new file. Run
it without `-Execute` to preview the moves. These two scripts belong to the
sibling JobSpy repository, not the SkillFreq CLI.

SkillFreq also contains [Jobspy/joblist.py](../Jobspy/joblist.py), a scraper helper
with search terms and lane metadata. It writes its dated CSV in the directory
from which it runs. Use the output of whichever scraper you already maintain.

Useful CSV columns are:

| Column | Purpose |
|---|---|
| `title`, `description` | The actual job content used for grading |
| `id`, `site`, `job_url` | Source identity and a link back to the posting |
| `company`, `date_posted`, `location` | Context for review and database analysis |
| `search_lane`, `search_term_used`, `review_priority` | Optional search context |

Keep descriptions when scraping. A URL alone is not enough for `grade-csv`; use
the [URL workflow below](#alternative-start-with-job-links) if descriptions are missing.
The final `role_lane` is determined from job content, not copied from `search_lane`.

The older `Jobspy/cleanJoblist.py` helper can filter a dated CSV into
`cleaned_jobs-M-D-YY.csv`, but it is not required before grading. Its own buckets
are separate from SkillFreq's final decisions. For broad market prevalence, use
the job population you intend to measure rather than automatically discarding
everything outside the target lane.

## 3. Optional: grade a specific CSV directly

Set these paths to your actual files. The date below is only an example.

```powershell
$jobsCsv = ".\import\jobs-9-12-26.csv"
$resultsCsv = "data\outputs\results-9-12-26.csv"

python -m skillfreq.cli grade-csv `
  --input $jobsCsv `
  --out $resultsCsv `
  --offline-grading
```

This extracts atomic technologies and broader capabilities, checks requirements,
scores role evidence, and produces fit, learning, confidence and apply decisions.
It does not scrape pages or call AI. It grades the rows supplied; it does not
automatically substitute PostgreSQL's deduplicated job population.

Each run produces three files.

| Output | What to do with it |
|---|---|
| `results-9-12-26-applications.csv` | Open in Excel to review jobs and mark applications |
| `results-9-12-26.csv` | Retain the full descriptions and grading evidence. Saving this file in Excel can corrupt long `grade_json` values. |
| `results-9-12-26.grading.yml` | Keep it with the CSV; it records the exact configuration used |

Offline grading has no prevalence input, so learning is null/unavailable
and includes an explicit reason. To get market-backed learning values,
complete step 4 and grade again without `--offline-grading`.

## 4. Add PostgreSQL market data

Skip this step if you only want an offline fit assessment. Otherwise, refresh
market data before generating your final results.

### Connect and import

Use the existing SkillFreq PostgreSQL installation. Connection settings come from
`.env`: either `DATABASE_URL`, or `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`
and optional `DB_PORT`.

```powershell
python -m skillfreq.cli excel-load `
  --table staging.jobs `
  --mode append `
  --log-file logging/excel_to_db_log/jobs_folder_load.log
```

With no `--folder` argument, this imports every CSV beneath `.\import`, including
subfolders, and records the source filename. Move successfully imported files outside
that intake tree before the next append run to avoid importing them again. Keep the
selected CSV available at `$jobsCsv` for grading, or update that variable if you move it.

`public.clean_jobs` normalizes and deduplicates `staging.jobs` for market analysis.
It retains postings with a title, company and description. The view definition
is in [db/views/clean_jobs.sql](../db/views/clean_jobs.sql). The loader does not
create this view; a fresh database needs that existing schema setup first.

### Refresh canonical skills and prevalence

```powershell
python -m skillfreq.cli refresh-job-skills
```

This reads `public.clean_jobs`, extracts the atomic technologies in
`market_skills.yml`, and updates the existing market tables and views. It also
creates/populates `job_skill_scope` on installations missing that schema evolution.

For a smaller, explicitly chosen population:

```powershell
python -m skillfreq.cli refresh-job-skills --since-days 90 --limit 1000
```

Each successful refresh replaces the current extraction scope. Prevalence is
**jobs mentioning a canonical skill / all jobs in that same scope**, including
jobs with no skill matches. A failed refresh leaves the previous successful
snapshot intact. Percentages overlap and should not be added together.

Query the results through your PostgreSQL client:

```sql
SELECT canonical_skill, jobs_mentioning_skill, total_jobs, prevalence_pct
FROM public.skill_prevalence
ORDER BY prevalence_pct DESC;
```

For a filtered dashboard, use `public.job_skill_prevalence_input`: filter the
population first, then aggregate its `mentions_skill` values by canonical skill.

### Grade with the refreshed market data

```powershell
python -m skillfreq.cli grade
```

This grades stored jobs from the last 90 posting-date days in `public.clean_jobs`
using the refreshed `public.skill_prevalence` view. No file paths are required.
The result CSV and matching snapshot receive a new timestamped basename.
Change the database window with `--since-days`, or select a specific file/output:

```powershell
python -m skillfreq.cli grade --input .\import\specific-jobs.csv
python -m skillfreq.cli grade --input .\import\specific-jobs.csv --out data/outputs/specific-results.csv
```

`--input` and `--out` are independent optional overrides; file grading still uses
the refreshed market data. Grading reads the latest refresh, without running a
new refresh itself. Learning points require a missing/weak
skill, an appropriate role lane, adjacent profile experience and a configured
growth path. A required technology can reduce fit while increasing learning value.
Unavailable market data is reported explicitly; grading can still complete.

## 5. Read the results and decide what to review

Start with `apply_decision`, then check `role_lane`, `fit_quality`, the scores and
their evidence. A high numeric score alone is not an instruction to apply.

| Field | Meaning |
|---|---|
| `apply_decision` | `apply_now`, `manual_review` or `skip` |
| `applied` | Starts as `FALSE` regardless of `apply_decision`. Change it to `TRUE` in `-applications.csv` after submitting an application. |
| `date_applied` | Review CSV only. Enter the submission date as `YYYY-MM-DD` or leave it blank. See [Notion date options](../README.md#choose-the-application-date). |
| `role_lane` | `target_lane`, `secondary_lane`, `bridge_lane`, `survival_lane` or `wrong_lane` |
| `fit_quality` | `good_fit`, `possible_fit` or `weak_fit` under the conservative decision policy |
| `fit_score` | Current-profile fit on a 0–100 scale |
| `learning_score` | Market-informed value of relevant growth skills, on a 0–100 scale |
| `confidence` | Explainable heuristic confidence, not a calibrated probability |
| `ai_review_required` | Whether ambiguity warrants adjudication; it does not invoke AI |
| `reason_codes` | Reasons and decision rules behind the result |
| `grade_json` | Full atomic/capability matches, gaps, lane scores, penalties and explanations |
| `grading_version`, `taxonomy_version` | Which grading configuration/implementation and market taxonomy were used |
| `score`, `raw_match` | Preserved legacy alignment score and threshold label |

`pre_ai_score` currently equals `fit_score`. The legacy `required_total` counts
detected scoring channels; use the typed requirement gaps inside `grade_json` for
actual required/preferred missing skills.

The review CSV keeps each job's original `id` and includes company and location
when available. It shortens oversized text with an ellipsis and flattens excessive
line breaks. For numeric IDs, import the `id` column as **Text** in Excel to keep
leading zeros and long numbers intact. Save as **CSV UTF-8**.

Edits stay in the review copy. Use a new output filename when grading again to
avoid overwriting your edits and resetting `applied` to `FALSE`.

For each promising posting, inspect required gaps, seniority and any exclusion
signals. Review ambiguous jobs yourself or pass their evidence to your existing AI
review process. SkillFreq does not automatically submit applications or make AI calls.
See [example grades](grading-examples.yml) for complete evidence records.

To inspect why a result landed in its lane, generate a trace for its `id`:

```powershell
python -m skillfreq.cli trace-job --input $resultsCsv --id <job-id> --out docs/generated/job-trace.md
```

The trace uses the same evaluator events as grading and shows rule inputs,
state changes, final owners and any rules stopped by an earlier decision. For a
configuration-wide view, run `policy-report`; use `policy-impact --rule <id>`
when considering a policy edit. These reports are observational and do not alter
career policy.

## 6. Save grading history when useful

Keep the results CSV and its matching `.grading.yml` as an audit trail for runs
you may want to revisit. Use a new output path for each retained run. The YAML
records configuration and implementation fingerprints; it does not contain the
Python source needed to execute that historical grader. Save a runnable grader
ZIP before changing its rules or code if you want to compare it later.

For reproduction, retain the input jobs, market snapshot, runnable grader and
runtime versions along with the results. See [preserving and reproducing a
grading run](grading-reproduction.md) for the retention checklist and replay steps.

To grade and append an audit record directly:

```powershell
python -m skillfreq.cli grade-csv `
  --input $jobsCsv `
  --out $resultsCsv `
  --persist-grades
```

This evolves the existing `skill_scores` table using `db/grading.sql`, stores the
configuration snapshot, and makes grades queryable through `job_grade_history`.
It requires the existing base `skill_scores` table. It does not import source jobs
into `staging.jobs` or refresh market prevalence. Repeating it appends another grade.

Alternatively, use the existing batch importer for source jobs, results and an
optional review workbook. If this is your chosen persistence route, omit
`--persist-grades` above to avoid saving the same grading run through both routes.

```powershell
python -m skillfreq.cli import-batch `
  --batch-id 2026-09-12 `
  --jobs-csv $jobsCsv `
  --scores-csv $resultsCsv `
  --review-xlsx data/analyze/results-9-12-26-review.xlsx
```

Omit `--review-xlsx` if you have no review workbook. The default review sheet is
`Base`. The importer writes `raw_jobs` and `skill_scores`, plus `calibration_runs`
and `calibration_results` when a review workbook is supplied. These are separate
from the `staging.jobs` market intake. Keep the `.grading.yml` beside a new-format
results CSV so the importer can validate and save its configuration snapshot.

`--batch-mode replace` explicitly clears and reloads that batch's existing records;
the default is append.

## Compare grading changes on the same jobs

Use this optional branch when investigating a grading change. Daily grading
uses the current checkout and available market data. A controlled comparison
uses two saved graders with one shared job list and one shared market snapshot.

```text
result = grade(grader code + configuration, job inputs, market snapshot, runtime)
```

**OLD and NEW identify grader versions, not the age of the jobs.** Both graders
can evaluate the same refreshed population. A version hash identifies the
grader's code/configuration, not its job list or market capture. Holding jobs,
market and runtime fixed lets you attribute result differences to the grader
change. Human review still determines whether those differences are improvements.

```mermaid
flowchart TD
    A[Save baseline grader before edits] --> B[Change rules or grading code]
    B --> C[Save candidate grader]
    D[Retain one exact job list] --> F[Compare saved baseline and candidate]
    E[Capture market once or reuse a retained capture] --> F
    A --> F
    C --> F
    F --> G[New comparison directory with old.csv and new.csv]
    G --> H[Review changes and record human judgments]
    H --> I[Keep the comparison and review workbook together]
```

### Choose what you want to measure

| Question | Grader | Jobs | Market |
|---|---|---|---|
| Reproduce a saved result | Same saved grader | Same retained inputs | Same retained capture |
| Evaluate a grader change | Baseline versus candidate | One shared job list | One shared capture |
| Evaluate a market refresh | One saved grader | One shared job list | Earlier versus refreshed capture |
| Evaluate both graders on new jobs | Baseline versus candidate | One shared new job list | One shared capture |

Keep the runtime fixed too. If graders, job membership and market values all
change together, the comparison cannot isolate which change caused a result.
Repeating a rolling database query may select different jobs or posting text.
Retaining `jobs.csv` fixes the actual identities and descriptions instead.

### Save, compare and review

1. **Save the baseline before editing.** `grading_snapshot.py save` archives the
   exact source and grading configuration, including uncommitted edits, plus a
   replay worker, version identities, checksums and runtime/package versions.
   Jobs and market values are separate inputs. Credentials and `.env` are not
   included. A YAML snapshot alone cannot reconstruct missing historical source.
2. **Retain the job list and market capture.** Use an existing export or a jobs
   CSV containing identities, titles and descriptions. Existing grade columns
   are ignored during comparison. After a normal market refresh,
   `capture-market` reads prevalence once; it does not refresh the database.
   Reuse an existing `market.json` when continuing a comparison on retained data.
   A job's recorded percentages are not a backup of the complete market mapping.
3. **Save the candidate after the targeted change.** Give both snapshots a
   short purpose/change description and date, such as
   `baseline-review-2026-10-09.zip` and
   `candidate-boomi-specialization-2026-10-10.zip`. Keep version hashes in the
   manifests. A new change needs a new snapshot filename.
4. **Compare the two archives.** `grading_snapshot.py compare` takes `--old`,
   `--new`, one `--input`, one `--market`, and a new `--out-dir`. Each grader
   runs its saved implementation in a separate process; the active checkout's
   rules are not substituted. Replay neither queries the database nor persists
   grades there. The directory is published only after both runs succeed.
   It retains exact copies of the four supplied inputs as `old.grader.zip`,
   `new.grader.zip`, `jobs.csv` and `market.json`. These files come from the saved
   baseline, saved candidate, chosen job export and captured market respectively.
   See [how to prepare each input](grading-snapshots.md#where-the-four-retained-inputs-come-from)
   for commands and the distinction between a new comparison and a historical replay.
5. **Review the paired CSVs.** In the calibration review app, select **Two
   grading exports**, set OLD to the new directory's `old.csv`, and NEW to its
   `new.csv`. Use a separate review workbook for a different comparison. To
   resume an existing workbook, use the same input paths recorded in it.
   Compare lanes, fit, decisions, AI-review flags/reasons and requirement evidence.
6. **Preserve the complete comparison.** Keep both archives, paired results,
   configuration/run records, shared inputs, comparison metadata and human
   judgments. Refreshing the database or editing the current grader does not
   update saved CSVs. Generate later comparisons in new directories.

### Know which artifact does what

| Artifact | Purpose |
|---|---|
| Grader ZIP | Runnable saved code/configuration, worker, runtime record and checksums |
| `jobs.csv` | Exact shared job inputs used by both graders |
| `market.json` | Full shared prevalence mapping and extraction provenance |
| `old.csv`, `new.csv` | Results from the two saved graders |
| `old.grading.yml`, `new.grading.yml` | Configuration and implementation fingerprints for each result |
| `old.run.json`, `new.run.json` | Versions, identities, market checksum and runtime/drift records |
| `comparison.json` | Pair identity, job count and retained-file checksums |
| Review workbook | Human judgments for its recorded pair of input paths |

Both graders must use the same taxonomy version as the captured market. The
comparison also checks recorded Python/package versions. A deliberate
`--allow-runtime-drift` run records the differences, but is no longer exact
runtime reproduction. Dependencies are version-recorded rather than bundled as
installable packages. File hashes establish integrity against the retained
records; they do not establish grading correctness.

For old exports with only a `.grading.yml`, restore the matching historical
source/configuration before saving a runnable archive. The detailed guide's
`save --expect-snapshot` check verifies that restoration. Loading historical
configuration under today's changed code creates a different grader.

### Current retained comparison and prepared next comparison

The October 9 historical comparison remains **`3678ae1f5835169c` →
`5e01f710d103c4c0`** on the retained 141 refreshed jobs and market capture. Its
`old.csv` and `new.csv` keep those meanings. The five-job human spot check used
two equivalent `5e01...` exports; it was a current-state review, not a
before/after improvement assessment.

The prepared next comparison is **`5e01f710d103c4c0` → `434d61fbf4dfe7b9`**,
covering the targeted Boomi specialization correction. Its dated baseline and
candidate archives reuse the same retained jobs and market. The destination is
`comparison-boomi-specialization-2026-10-10`; the comparison has not been run as
part of this documentation update. For this next run, the prior comparison's
NEW grader becomes the baseline OLD grader. The earlier comparison stays intact.

Use the [current comparison command](grading-snapshots.md#current-comparison-baseline-versus-boomi-correction)
when ready. The [historical lineage audit](grading-lineage-audit-2026-10-10.md)
records the verified versions and saved-result differences. Detailed commands,
runtime handling and historical recovery remain in
[grading-snapshots.md](grading-snapshots.md).

## 7. Choose a resume and apply

After reviewing a posting, optional resume routing can suggest an existing variant:

```powershell
$env:NOTION_TRACKER_PATH = (Get-Location).Path
python -m skillfreq.cli route `
  --input $resultsCsv `
  --out data/outputs/routed-results.csv `
  --title-col title `
  --jd-col description
```

The current router requires `NOTION_TRACKER_PATH` as its input base directory. This
example points it at the repository root. It adds a recommended resume and routing
reasons to a CSV; it does not send anything to Notion or rewrite your resume.

You can also inspect resume signals and count recurring titles:

```powershell
python -m skillfreq.cli extract --file data/inputs/resume.pdf
python -m skillfreq.cli titles $resultsCsv --title-col title
```

Resume extraction prints evidence; review it before editing your profile. Make the
final application decision using the posting, blockers and evidence you've reviewed.

## Alternative: start with job links

If you have URLs instead of usable descriptions:

```powershell
python -m skillfreq.cli fetch --input $jobsCsv --output data/inputs/links.txt
python -m skillfreq.cli run `
  --input data/inputs/links.txt `
  --out data/outputs/results-from-links.csv `
  --offline-grading
```

`fetch` attempts to obtain usable links; `run` retrieves and grades their pages.
You can also create `links.txt` yourself with one URL per line. Failed or blocked
fetches are recorded in `data/outputs/failures.csv` when using that output folder.
Omit `--offline-grading` for market data and add `--persist-grades` for history.

The older `run --no-scrape` path reads **today's raw `jobs-M-D-YY.csv`** from
`JOBSPY_DATA_PATH` (default `../JobSpy`). Its required `--input` argument does not
select the CSV in that mode. Use `grade-csv --input ...` when choosing a specific
raw or cleaned CSV yourself.

Add `--nlp-diagnostics` to `run` only if you want supplemental noun-phrase output
in `extracted_skills_*.txt`. Those phrases do not become canonical skills or grades.

## Configuration and troubleshooting

| File | Edit it to change |
|---|---|
| `configs/profile.yml` | Your strengths, explicit technology knowledge and growth paths |
| `configs/market_skills.yml` | Atomic technology names and aliases; refresh market data afterward |
| `configs/skills.yml` | Broader capabilities and their relationships to atomic technologies |
| `configs/roles.yml` | Lane evidence, exclusions and resume routing |
| `configs/requirements.yml` | Requirement headings, blockers and seniority signals |
| `configs/weights.yml` | Weights, penalties, thresholds, fit, learning and confidence settings |
| `configs/resume_signal.yml` | Supplemental resume evidence and domains |

| Symptom | Check |
|---|---|
| Learning is blank/null | Check `market_context` and diagnostics; market data was unavailable. A real zero means no eligible growth contribution |
| Market scope missing or taxonomy mismatch | Run the existing `refresh-job-skills` workflow after verifying database setup and intended scope |
| Refresh cannot find `clean_jobs` | The existing clean-job database view must be installed first |
| Job has little/no evidence | Confirm the CSV actually contains its description |
| Repeated intake rows | Folder append reloads every CSV beneath the intake folder |
| URL fetch failed | Inspect `failures.csv` and `logging/skillfreq_log_*.log` |
| Unexpected lane or apply decision | Inspect matched rules, penalties, gaps and confidence in `grade_json` |

The CLI's global DB timeout flags configure the existing import/refresh commands;
put them before the command name. For example:

```powershell
python -m skillfreq.cli --db-statement-timeout 180 refresh-job-skills
```

The grading market/history helpers currently use their own bounded waits. See
`python -m skillfreq.cli <command> --help` for each command's available options.

## Optional Docker run

Local Python is the main workflow. To try offline CSV grading in the existing image:

```powershell
docker build -t skillfreq .
docker run --rm `
  -v "${PWD}/data:/app/data" `
  -v "${PWD}/configs:/app/configs" `
  -v "${PWD}/logging:/app/logging" `
  skillfreq grade-csv --input data/inputs/jobs.csv --out data/outputs/results.csv --offline-grading
```

Place the chosen CSV in `data/inputs/jobs.csv` first. The bind mounts keep outputs
and logs after the container exits. The current Dockerfile does not include the
`db` directory, so use the local workflow for database migrations and persistence.
