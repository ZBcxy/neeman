# Phase 3 — Agent Intelligence Acceptance Record

## Scope

Phase 3 covers:

- Planning Engine and bounded task decomposition.
- Dependency-aware DAG validation and sequential execution.
- Dynamic replanning and bounded self-correction.
- Step-level and overall-goal result verification.
- Execution-state persistence and restart recovery.
- Long-running task inspection and interrupted-step reconciliation.

## Acceptance evidence

Status: **Windows local acceptance passed; GitHub Actions cross-platform validation remains blocked before job steps start. Phase 3 is not yet fully closed.**

### Automated validation (Windows)

- `python -m compileall -q aether main.py tests` — passed.
- `python -m pytest -q` — **407 passed in 7.38s**.
- `python -m pytest -q tests/test_planning_interruption.py tests/test_planning_resume.py tests/test_planning_tool_evidence.py` — **3 passed in 3.09s**.

The focused interruption/resume/evidence tests were rerun separately and are included in the full-suite total; they are not additional unique tests.

### Interactive Windows CLI validation

Performed against the Phase 3 branch using the configured DeepSeek provider:

- CLI startup initialized Agent Runtime, Model Gateway, Planning Engine, and Task Recovery Storage.
- A real planning task decomposed a calculator request into two DAG steps.
- The calculator tool approval prompt displayed the tool name and arguments and defaulted to denial; explicit user approval allowed execution.
- Calculator returned `56088` for `123 × 456`; the assistant reported the matching result.
- `/tasks` displayed the completed task, task ID, plan revision, and step count.
- `/plan <task_id>` displayed the two-step dependency chain and persisted calculator evidence (`succeeded`, output `56088`).
- After exiting and restarting the CLI, `/tasks` still displayed the same completed task, confirming task persistence across process restart.

### GitHub Actions status

The push and pull-request workflow runs for head commit `a03372df321aa6c6d383eb3264f23b47368eea7c` both concluded as failures. Each run reported all four matrix jobs as failed, but every job had `steps: null` and `logs_url: null`. Failed jobs were rerun and returned the same no-step/no-log result.

These results do **not** establish a test assertion failure, nor do they establish a successful CI run. The runner/job-startup cause is undetermined. Cross-platform CI validation remains outstanding.

## Operational limits

- Ready DAG steps are currently executed sequentially.
- Result review is model-assisted, not independent proof of external side effects.
- An interrupted or post-tool-failure step requires user reconciliation before resume.
- SQLite task state is redacted but not encrypted.
- There is no multi-process task lease or distributed scheduler.
- Interactive CLI acceptance exercised a successful task and restart persistence. A real process interruption during an in-flight external side effect was not induced manually; interruption safety is covered by automated tests.

The storage hardening and multi-process controls are deferred to the final Security & Reliability phase.
