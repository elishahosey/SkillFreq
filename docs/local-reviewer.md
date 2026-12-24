# Local Ollama second opinion

The deterministic grade is authoritative. The optional reviewer never replaces its
lane, fit score, blockers, application decision, requirement evidence, or reasons.
Normal grading, CSV exports, PostgreSQL storage, and calibration configuration are
unchanged. There is no automatic model call in the batch pipeline.

## Run one live smoke test

From the repository root, with Ollama running locally:

```powershell
.\.venv-skillfreq\Scripts\python.exe -m pip install -r requirements.txt
ollama pull qwen3.5:4b
.\.venv-skillfreq\Scripts\python.exe scripts/test_local_reviewer.py --output data/outputs/local-review-smoke.json
```

Skip the pull if the model is installed. The script uses a representative mixed
data/backend job that the existing grader requests review for. It prints review
status and saves an audit artifact containing the job, full deterministic grade,
compact context, and separate `ai_review`. Existing output files are never overwritten;
choose a new filename for subsequent runs. Without `--output`, JSON goes to stdout.
Exit status is zero only for a validated successful review; failed/skipped is one.

Use `--model` to select another installed local model and `--timeout` to change the
120-second request timeout. The endpoint is explicitly `http://127.0.0.1:11434`;
`OLLAMA_HOST` and HTTP proxy environment settings cannot redirect requests.
The official client is pinned to `ollama==0.6.3`; Pydantic v2 was already present.
Requests use JSON schema, temperature zero, no streaming or thinking, an 8192-token
context window, and a 512-token output limit. There are no retries or model downloads
inside the adapter. The timeout is the HTTP client's operation timeout.

## Integration and storage boundary

`grade_job` already calls `should_request_ai_review` with its grading configuration
and saves the answer in `grade.ai_review_required`. The explicit integration seam is:

```python
from skillfreq.score.grading import grade_job
from skillfreq.local_reviewer import review_if_requested

grade = grade_job(job, grading_context)
attempt = review_if_requested(job, grade, enabled=True)
record = {
    'deterministic_grade': grade.to_dict(),
    'ai_review': attempt.model_dump(),
}
```

The default `enabled=False` and a false stored review flag each skip the call without
creating a client. Reading the stored flag preserves the original trigger decision
even if the current configuration has changed. No new trigger policy is introduced.
The smoke script demonstrates this seam; the production batch pipeline is not opted in.
Do not place `ai_review` inside `grade_json` or the PostgreSQL deterministic payload.

## Schema and evidence

`ReviewerResult` requires five strict booleans: `role_identity_ok`,
`seniority_mismatch`, `requirement_interpretation_ok`, `possible_blocker`, and
`human_review_recommended`. `reason` is a nonblank string of at most 600 characters.
Unknown keys, missing fields, coerced booleans, and prose/code fences are rejected.
The adapter follows Ollama's [structured-output pattern](https://docs.ollama.com/capabilities/structured-outputs):
send the Pydantic JSON schema and validate the returned JSON against that schema.

The model sees only a projection of existing evidence:

- Title and description; detected lane, fit score, and application decision.
- Required/preferred detected skills, missing atomic/capability skills, requirement
  groups with source text, candidate satisfaction, and unsatisfied groups.
- Blockers, deterministic reasons, confidence, review flags, and AI-trigger reasons.
- Seniority terms/title levels, required years, candidate experience range/gap,
  years evidence/anomalies, lead-like flags, ownership and clearance evidence.
- Matched role signals and exclusion signals with lane, scope, terms, and exclusion flag.

Long descriptions retain the first 3000 and last 1000 characters; other strings
are capped at 240 characters and lists at eight entries. `truncated_fields` explicitly
identifies omissions. No matching/parsing/scoring policy is rerun by the builder.
It omits rule histories, observability internals, market prevalence, weights, and
configuration snapshots. Clipping can omit relevant evidence, so this is a second
opinion and schema validity does not establish factual correctness.

## Failures and later calibration

`review_context(context)` returns a typed result or raises `LocalReviewError` with
a clear code for missing dependencies, unavailable Ollama/model, timeout, server
error, malformed/incomplete output, or schema validation failure.
`review_if_requested` contains those errors and unexpected reviewer exceptions,
logs a warning, and returns `status='failed'`, error code/detail, model and elapsed
seconds with no fabricated review. Deterministic grading remains usable.

For a later human-reviewed case, `--input case.json` accepts a job object containing
`title` and `description`, optionally with a saved `deterministic_grade` mapping or
`grade_json` mapping/JSON string. Saved grades must match this branch's schema.
Without a saved grade it grades using current config, offline. The CLI always honors
the saved review flag; deliberately reviewing untriggered calibration controls can
use the explicit `review_context(build_review_context(job, grade))` function.

The six output fields and recorded latency support a later 10–15 case comparison.
Quality metrics, reviewed-label evaluation, batch/DB persistence, automatic decisions,
and any policy based on reviewer output are deferred.

Normal tests use mocks and do not need a running Ollama server:

```powershell
.\.venv-skillfreq\Scripts\python.exe -m unittest discover -s tests -p test_local_reviewer.py -v
```
