# Phase 0 — Architecture Audit

**Repository:** `ZBcxy/aether-agent`  
**Baseline:** `main` at `3cbcae5414baee5a9bd4a09ad4d253d80d8910fd`  
**Audit branch:** `audit/phase-0-architecture`  
**Status:** Initial static audit; runtime tests and local-environment verification remain pending.

## 1. Executive summary

The repository is a small Python modular monolith with a working first-pass model/tool loop, provider adapters for OpenAI-compatible APIs and Anthropic, a tool registry/executor/controller, configuration dataclasses and loader, SQLite tool-audit storage, secret redaction, and Windows log-directory ACL management.

The README describes a much broader platform (planning, context management, memory, workspace, sandboxed execution, multiple application surfaces, and multi-agent coordination). Those are roadmap intentions, not capabilities present in this baseline. The immediate engineering priority is to close the gap between the documented security model and the actual runtime wiring, then establish automated tests and deterministic configuration composition before adding new platform subsystems.

## 2. Current repository inventory

- `main.py`: interactive Rich CLI entry point.
- `aether/core/runtime.py`, `task.py`: in-memory task lifecycle and model/tool loop.
- `aether/models/gateway.py`: OpenAI-compatible and Anthropic model adapters.
- `aether/tools/base.py`, `protocol.py`, `registry.py`, `executor.py`, `tool_controller.py`, `builtin.py`, `audit.py`: tool definitions, protocol objects, registration, schema validation, execution, approval coordination, built-ins, and SQLite audit records.
- `aether/security/tool_permission.py`, `windows_acl.py`: permission policy and Windows log-directory ACL controls.
- `aether/config/defaults.py`, `settings.py`, `loader.py`, `paths.py`, `secrets.py`: settings model, JSON loader, path resolution, and environment-backed secrets.
- `aether/logging/*`: redaction, logging filters, handler setup, and secret synchronization.
- `config/settings.json`, `.env.example`, `requirements.txt`, `README.md`.
- No test suite or CI workflow is present in the tracked baseline. The local `tests/` directory was intentionally excluded from the repository, so its contents have not been audited here.

## 3. Findings

### P0 — Runtime does not enforce the configured default tool permission

**Evidence:** `config/settings.json` and `aether/config/defaults.py` specify `security.default_tool_permission = require_approval`. `ToolPermissionPolicy` also defaults to `REQUIRE_APPROVAL`. However, the default `AgentRuntime` construction creates `ToolController` without a permission policy or approval handler. In this legacy path, `approval_required_tools` defaults to an empty set, so registered tools are executed without approval.

**Impact:** The effective default behavior contradicts the documented Security First / default-approval posture. The policy class existing in isolation does not provide protection unless it is wired into the runtime.

**Required remediation:** Make runtime construction consume validated `Settings`, create and inject a `ToolPermissionPolicy` from security settings, and fail closed when an approval-required tool has no approval handler. Add tests that prove default configuration cannot execute a tool without approval, explicit deny always rejects, and explicit allow works only when configured.

### P1 — Configuration is not the source of truth for runtime behavior

**Evidence:** `SettingsLoader` and typed settings exist, but `main.py` constructs `AgentRuntime()` directly. `ModelGateway` independently reads provider/model/key/base URL from environment variables and hard-codes timeout, retry count, temperature, and request token defaults. Runtime max tool rounds and stream behavior are not sourced from the JSON settings file.

**Impact:** The checked-in settings file can appear authoritative while actual runtime behavior is controlled by separate defaults and environment variables. This makes deployment, testing, and debugging unpredictable.

**Required remediation:** Introduce one explicit application bootstrap/composition root. Load settings once, load secrets separately, inject model/runtime/security/storage dependencies, and document precedence. Keep credentials out of JSON settings.

### P1 — Task lifecycle and execution context are volatile and not recoverable

**Evidence:** `AgentRuntime.tasks` is an in-memory dictionary. `AgentTask` contains basic status/timestamps/result fields, while `execute_stream` constructs a fresh local message list and does not persist messages, tool calls, or intermediate state.

**Impact:** Process restart loses task history and in-progress work. There is no durable event trail or reliable pause/resume mechanism.

**Required remediation:** Define task and event persistence contracts before selecting infrastructure. Start with a small SQLite-backed repository and append-only task events; keep the storage interface replaceable.

### P1 — Context growth is unbounded within a task

**Evidence:** The runtime appends assistant tool-call messages and complete tool results to one in-memory message list and sends the accumulated list on every subsequent model request. There is no token budget, summarization, retention policy, or tool-output compaction layer.

**Impact:** Long tasks can grow input-token usage and latency substantially, and may eventually exceed provider context limits.

**Required remediation:** Add a provider-neutral context manager with explicit budgets, message accounting, tool-output size limits, and deterministic compaction. Preserve raw tool artifacts separately where needed; do not silently discard evidence.

### P1 — Tool timeout does not terminate synchronous work

**Evidence:** `ToolExecutor.execute` runs synchronous handlers via `asyncio.to_thread` and wraps the awaitable with `asyncio.wait_for`.

**Impact:** A timeout cancels the awaiting coroutine/future but cannot forcibly stop a Python worker thread already running. A timed-out tool may continue side effects after Runtime reports timeout.

**Required remediation:** Treat thread timeout as an observation, not cancellation. For operations requiring hard deadlines or side-effect containment, use a process boundary with termination semantics. Define cancellation behavior in the tool contract and test late completion/side effects.

### P1 — Audit persistence is optional and does not yet provide complete task-level provenance

**Evidence:** SQLite `AuditStorage` exists, but the default Runtime/Executor does not construct or inject it. Executor records do not populate task ID or tool-call ID, despite those columns existing in `AuditRecord`. Persistence failures are stored only in `last_audit_storage_error`.

**Impact:** The project can claim an audit subsystem while normal CLI runs may produce only in-memory records, with incomplete linkage and no durable task-level history.

**Required remediation:** Wire audit storage through bootstrap; pass task/call correlation IDs through controller and executor; make audit persistence failure policy explicit; add retention and query tests.

### P1 — Tool errors and audit fields need a data-classification/redaction boundary

**Evidence:** Executor formats arbitrary exception text into `ToolResult.error` and persists error text in SQLite audit records. The logging redactor is applied to logging handlers, not automatically to model tool-result messages or audit storage.

**Impact:** Secrets or sensitive local paths included in exception messages may be returned to the model or persisted in audit data.

**Required remediation:** Define structured, user-safe tool errors separately from internal diagnostic details. Apply a shared redaction policy before model-visible output and persistent audit writes; test with synthetic credentials.

### P2 — Model gateway has import-time and provider-specific configuration side effects

**Evidence:** `aether/models/gateway.py` calls `load_dotenv()` at module import and reads environment variables in its constructor. Provider request settings are embedded in the gateway rather than injected as typed configuration.

**Impact:** Importing the module mutates process environment, tests become order-sensitive, and configuration is harder to reason about or swap.

**Required remediation:** Remove import-time environment loading; inject explicit model settings and secret provider. Keep provider adapters behind a stable protocol.

### P2 — Built-in tool registration makes an empty registry non-empty implicitly

**Evidence:** Runtime automatically registers built-ins whenever the supplied registry has zero tools.

**Impact:** A caller cannot intentionally create a runtime with no tools by passing an empty registry. This weakens explicit capability configuration and complicates isolated tests.

**Required remediation:** Make built-in registration an explicit bootstrap decision or constructor option.

### P2 — Dependency manifest appears to mix direct and transitive/environment packages

**Evidence:** `requirements.txt` contains a large set of unrelated heavyweight packages and multiple transitive packages, plus both a pinned and unpinned `python-dotenv` declaration.

**Impact:** Install size, resolution complexity, platform compatibility, and supply-chain review burden increase. The intended supported Python/platform matrix is not documented in the manifest.

**Required remediation:** Inventory actual imports, distinguish runtime/dev/optional dependency groups, pin only direct dependencies where appropriate, and validate clean installs on supported platforms before changing versions.

### P2 — Lifecycle and observability contracts are incomplete

**Evidence:** Runtime exposes a task dictionary and a streaming generator but no unified event model, task cancellation API, progress events, or explicit lifecycle state for model/tool operations. `close()` only closes the model client.

**Impact:** A future CLI/Desktop/Web interface would otherwise need to infer internal state or duplicate orchestration logic.

**Required remediation:** Define typed runtime events and explicit start/pause/cancel/complete transitions. Keep application interfaces as consumers of the same runtime event stream.

## 4. Existing strengths to preserve

- Provider response normalization into `AssistantTurn`.
- JSON Schema validation before tool handler invocation.
- A distinct tool controller and permission-policy abstraction.
- Approval defaults to rejection when an approval handler is absent and approval is actually requested.
- SQLite audit schema already includes task and tool-call correlation fields.
- Settings reject known sensitive field names and use atomic JSON replacement.
- Logging redaction is designed to fail closed at the handler filter.
- Windows ACL manager contains explicit path checks and rollback-oriented ACL changes; it requires a separate platform-specific test review.

## 5. Architecture target for the next increments

Keep the modular monolith. Do not introduce PostgreSQL, Redis, Qdrant, microservices, or Rust execution merely because they appear in the long-term vision. First establish clear Python interfaces and tests.

Recommended dependency direction:

```text
CLI / future Desktop / API
          |
  Application Bootstrap
          |
      AgentRuntime
   /      |       \\
Task   Context   Capability
Store  Manager   Registry
          |
    Model Gateway
          |
 Tool Controller ---- Permission Policy
          |
     Tool Executor
          |
  Isolated execution boundary (later)
          |
 Audit / Events / Metrics
```

The runtime should depend on interfaces, not concrete storage or UI implementations. Model credentials should be supplied through a secret provider and never included in serializable settings.

## 6. Execution plan and acceptance gates

### Gate 0 — Baseline and test harness
- Record the baseline commit and supported Python versions.
- Restore or recreate a tracked test suite; do not assume the excluded local tests are complete.
- Add CI for lint/type checks and unit tests.
- Acceptance: clean environment install and deterministic test run.

### Gate 1 — Security policy wiring (first code change)
- Load settings in the application bootstrap.
- Build `ToolPermissionPolicy` from `SecuritySettings`.
- Ensure the default runtime requires approval and fails closed if no approval UI/handler exists.
- Acceptance: tests prove default-deny/approval behavior and no tool side effects occur before approval.

### Gate 2 — Runtime lifecycle and event contracts
- Introduce task repository and typed runtime events.
- Define cancellation and shutdown semantics.
- Acceptance: task state transitions and event ordering are tested.

### Gate 3 — Context and cost accounting
- Add context budget interfaces and tool-result compaction.
- Capture provider usage metadata where available, with clear unknown values when not reported.
- Acceptance: context growth is bounded and per-task usage/cost records are testable.

### Gate 4 — Audit and execution reliability
- Correlate task, tool-call, and execution IDs.
- Separate public error results from private diagnostics.
- Specify hard timeout isolation for side-effecting tools.
- Acceptance: audit trail survives restart and timeout tests cover late side effects.

### Gate 5 — Workspace and planning
- Build workspace/task artifacts on top of stable task/event contracts.
- Add lightweight planning only after runtime/context foundations are stable.
- Acceptance: plan steps, artifacts, and verification evidence are linked to task events.

## 7. Audit limitations

This is a static source review of the tracked GitHub baseline. The audit did not execute the application, install dependencies, run tests, inspect the user's local-only `tests/` directory, or validate Windows ACL behavior on a live Windows filesystem. Findings should be treated as code-level observations pending targeted reproduction and regression tests. This document is not a formal penetration test or security certification.
