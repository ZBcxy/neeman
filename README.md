# NE'EMAN

**Plan · Execute · Accomplish**

NE'EMAN 是一个模块化、模型无关、工具无关的通用自主智能体平台。平台以 `AgentRuntime` 为核心，将目标理解、任务规划、工具调用、记忆检索、多智能体协作、权限审批与审计统一在同一套运行时中，并通过 CLI、Web、Desktop 与 HTTP API 对外提供一致的应用入口。

当前版本：`0.1.0`

## 架构概览

NE'EMAN 采用模块化单体架构，应用层与核心层解耦，所有外部入口统一经过 `ApplicationService` 调用 Runtime，不直接修改任务或审批状态。

```text
┌──────────────────────────────────────────────────────────────┐
│ Application Layer                                            │
│  CLI  │  Web Console  │  Desktop  │  Local HTTP API           │
│                 ApplicationService                           │
│   Configuration / Task Monitoring / Agent Management /       │
│   Tool Approval Broker / Audit Access                        │
└─────────────────────────────┬────────────────────────────────┘
                              │
┌─────────────────────────────▼────────────────────────────────┐
│ Agent Core                                                   │
│  AgentRuntime                                                │
│   ├─ Planning Engine        ├─ Context Manager               │
│   ├─ Model Gateway          ├─ Memory Manager                │
│   ├─ Tool Registry          ├─ Tool Controller / Policy      │
│   ├─ Tool Executor          ├─ Task Lifecycle / Leases       │
│   └─ Multi-Agent Runtime    └─ Audit & Observability         │
└─────────────────────────────┬────────────────────────────────┘
                              │
┌─────────────────────────────▼────────────────────────────────┐
│ Infrastructure                                               │
│  SQLite Storage  │  Secret Manager  │  Logging & Redaction   │
│  Sandbox Backend │  KMS / Encryption │  Vector Backend       │
└──────────────────────────────────────────────────────────────┘
```

### 设计原则

- **模型无关**：`ModelGateway` 隔离模型协议差异，支持 `openai-compatible` 与 `anthropic` 协议，模型与供应商可替换。
- **工具无关**：工具通过声明式 `ToolDefinition` / `ToolManifest` 注册，支持内置工具、自定义工具、MCP 与本地插件。
- **运行时可控**：模型只负责推理与提议；权限检查、审批、执行、验证、状态管理均由 Runtime 控制。
- **默认拒绝**：工具审批、计划审批、审计写入失败、沙箱不可用等关键边界均采用 fail-closed 策略。
- **作用域隔离**：任务、记忆、Agent、工作区均按显式作用域访问，跨作用域访问被拒绝并记录审计。
- **统一多端语义**：CLI、Web、Desktop、API 共享同一 Runtime 授权状态、任务观测与审计记录。

## 核心模块

### Runtime 与模型

| 模块 | 路径 | 职责 |
|---|---|---|
| Agent Runtime | `neeman/core/runtime.py` | 任务执行、计划审批、步骤调度、工具循环、中断恢复、任务观测 |
| Task Model | `neeman/core/task.py` | 任务状态、计划引用、审批快照、观测数据 |
| Task Storage | `neeman/core/task_storage.py` | SQLite 任务持久化、租约、心跳、加密、恢复 |
| Context Manager | `neeman/core/context_manager.py` | 上下文预算与压缩管理 |
| Model Gateway | `neeman/models/gateway.py` | 模型协议路由、凭据解析、用量归一化、统一调用接口 |
| Provider Adapters | `neeman/models/openai_compat.py`、`anthropic_adapter.py` | OpenAI-compatible 与 Anthropic 协议适配 |

### 规划、工具与安全

| 模块 | 路径 | 职责 |
|---|---|---|
| Planning Engine | `neeman/planning/engine.py` | 直接对话/计划双模式、计划生成、复核、重规划、步骤证据 |
| Plan Models | `neeman/planning/models.py` | 计划、步骤、状态、依赖与校验 |
| Tool Registry / SDK | `neeman/tools/registry.py`、`sdk.py` | 工具注册、声明式 Manifest、自定义工具封装 |
| Tool Controller | `neeman/tools/tool_controller.py` | 权限策略、工具审批、审批上下文 |
| Tool Executor | `neeman/tools/executor.py` | 工具执行、超时、隔离、验证、审计 |
| Capability Discovery | `neeman/tools/discovery.py` | 工具能力检索、风险过滤与目录 |
| Tool Lifecycle | `neeman/tools/lifecycle.py` | 工具启停、废弃、升级、注销与审计 |
| Sandbox | `neeman/tools/sandbox.py`、`windows_sandbox.py` | Linux Bubblewrap / Windows 原生隔离能力 |
| MCP | `neeman/tools/mcp.py` | 标准输入输出 JSON-RPC MCP 客户端与工具注册 |
| Plugins | `neeman/tools/plugins.py` | 本地插件 Manifest、安装、卸载、回滚 |
| Permission Policy | `neeman/security/tool_permission.py` | 工具权限合并与判定 |
| KMS | `neeman/security/kms.py` | 密钥提供器与加密上下文 |

### 记忆与多智能体

| 模块 | 路径 | 职责 |
|---|---|---|
| Memory Manager | `neeman/memory/manager.py` | 作用域记忆读写、检索、分享、遗忘、审计 |
| Memory Storage | `neeman/memory/storage.py` | SQLite 记忆存储、加密、事件记录 |
| Retrieval / RAG | `neeman/memory/retrieval.py`、`context.py` | 语义检索、排序、RAG 上下文构建 |
| Ingestion | `neeman/memory/ingestion.py` | 本地文档/文本摄取与分块 |
| Vector Backend | `neeman/memory/vector_index.py` | 可选 Qdrant 向量索引 |
| Agent Registry | `neeman/agents/registry.py` | Agent Profile 注册、启停、查询与审计 |
| Agent Isolation | `neeman/agents/isolation.py` | 工具过滤、权限收紧、工作区、记忆隔离 |
| Agent Communication | `neeman/agents/communication.py` | 有界收件箱、消息授权、脱敏与审计 |
| Delegation / Collaboration | `neeman/agents/delegation.py`、`collaboration.py` | 子任务委派、共享任务板、协作编排 |

### 应用层

| 模块 | 路径 | 职责 |
|---|---|---|
| Application Service | `neeman/applications/service.py` | 统一门面，聚合 Runtime、配置、任务、Agent、审批与审计 |
| HTTP API | `neeman/applications/api.py` | 本地认证 JSON API、静态资源服务、安全响应头 |
| Web Console | `neeman/applications/web.py` | 内置控制台前端资源 |
| Desktop | `neeman/applications/desktop.py` | 本地桌面启动器与可选 Tk 状态窗口 |
| CLI | `neeman/applications/cli.py` | `python -m neeman.applications` 命令入口 |
| Approval Broker | `neeman/applications/approvals.py` | 跨界面共享工具审批队列 |
| Configuration | `neeman/applications/configuration.py` | 配置校验、脱敏、更新与凭据管理 |
| Task Monitoring | `neeman/applications/task_monitoring.py` | 任务创建、执行、审批、取消、审计查询 |
| Agent Management | `neeman/applications/agent_management.py` | Agent 管理接口 |

## 执行链路

```text
用户目标
   │
   ▼
AgentRuntime ──► PlanningEngine
   │                 │
   │        ┌────────┴────────┐
   │        ▼                 ▼
   │    direct_chat       执行计划
   │   直接回复完成       waiting_approval
   │                          │
   │                    人工批准计划
   │                          │
   │                          ▼
   │                   DAG 步骤执行
   │                          │
   │                   ModelGateway ──► 工具调用提议
   │                          │
   │                   ToolController
   │                   权限检查 / 人工审批
   │                          │
   │                   ToolExecutor
   │                   执行 / 超时 / 验证 / 审计
   │                          │
   │                   PlanningEngine 结果复核
   │                          │
   │                   完成 / 重规划 / 暂停 / 失败
   ▼
任务结果、观测数据、审计记录持久化
```

任务状态：`created`、`running`、`waiting_approval`、`paused`、`completed`、`failed`、`cancelled`。

计划执行支持 DAG 依赖、步骤超时、总预算、有限重试与重规划；执行中断或工具失败时，任务进入 `paused`，需要用户核对中断步骤后再恢复。

## 目录结构

```text
NEEMAN/
├── .env                      # 本地环境变量/模型凭据（Git 忽略）
├── .gitignore
├── config/
│   └── settings.json         # 非敏感运行配置
├── main.py                   # 传统 Rich 交互式 CLI
├── neeman/
│   ├── agents/
│   ├── applications/
│   ├── config/
│   ├── core/
│   ├── logging/
│   ├── memory/
│   ├── models/
│   ├── planning/
│   ├── security/
│   └── tools/
├── pyproject.toml            # uv / hatchling 项目与构建配置
├── uv.lock                   # uv 依赖锁文件
├── requirements-core.txt     # 运行时依赖（pip 兼容）
└── requirements.txt          # 运行时依赖入口（pip 兼容）
```

## 安装与分发

要求 Python 3.11+，推荐使用 [uv](https://docs.astral.sh/uv/)。NE'EMAN 通过 `uv tool` 安装到独立环境，不会污染当前项目的 Python 依赖。

### 一条命令安装（GitHub）

```bash
uv tool install git+https://github.com/ZBcxy/neeman.git
```

安装后可在任意目录执行：

```bash
neeman --version
neeman --help
neeman serve --host 127.0.0.1 --port 8787
```

Windows PowerShell 使用相同命令。如果安装后提示找不到 `neeman`，先运行 `uv tool update-shell`，然后重新打开终端。

### 更新与卸载

```bash
uv tool upgrade neeman
uv tool uninstall neeman
```

安装指定版本（Git tag）时，例如：

```bash
uv tool install git+https://github.com/ZBcxy/neeman.git@v0.1.0
```

### 源码开发

```bash
git clone https://github.com/ZBcxy/neeman.git
cd neeman
uv sync --locked
uv run python main.py
uv run neeman --help
```

### 本地构建分发包

```bash
uv lock --check
uv build
```

构建产物位于 `dist/`，包含 wheel 和源码包。也可以从本地 wheel 安装：

```bash
uv tool install dist/neeman-0.1.0-py3-none-any.whl
```

### 运行路径约定

- **源码模式**：以仓库根目录为应用目录，使用 `config/settings.json`、`data/neeman.db`、`.env`。
- **安装包模式**：以用户目录 `~/.neeman` 为应用目录（Windows 为 `%USERPROFILE%\.neeman`）：
  - 配置：`~/.neeman/config/settings.json`
  - 数据：`~/.neeman/data/neeman.db`
  - 环境变量文件：`~/.neeman/.env`
- 任意模式均可通过 `NEEMAN_HOME=/path/to/home` 指定自定义应用目录。
- `.env` 和进程环境变量优先级高于持久化配置；Provider 凭据不会写入配置文件。

### GitHub Release

维护者推送与 `neeman/__init__.py` 中版本号匹配的 tag（例如 `v0.1.0`）后，GitHub Actions 会构建 wheel / sdist，并将构建产物附加到对应的 GitHub Release。普通用户仍可直接从默认分支安装，无需等待 PyPI 发布。

## 配置

### 模型与环境变量

`.env` 保存模型连接与凭据，不进入 Git，也不写入 `config/settings.json`。

```dotenv
NEEMAN_PROVIDER=deepseek
NEEMAN_MODEL=deepseek-flash
NEEMAN_BASE_URL=https://api.deepseek.com
NEEMAN_API_KEY=sk-...
```

常用变量：

| 变量 | 说明 |
|---|---|
| `NEEMAN_PROVIDER` | 统一供应商选择：`deepseek`、`openai`、`openai-compatible`、`anthropic`、`claude` |
| `NEEMAN_PROTOCOL` | 直接指定协议：`openai-compatible` 或 `anthropic` |
| `NEEMAN_MODEL` | 模型名称 |
| `NEEMAN_BASE_URL` | 模型服务 Base URL |
| `NEEMAN_API_KEY` | 统一模型凭据，优先级最高 |
| `OPENAI_API_KEY` / `DEEPSEEK_API_KEY` / `ANTHROPIC_API_KEY` | 兼容凭据，仅按协议匹配使用，不能跨协议回退 |
| `NEEMAN_EMBEDDING_MODEL` / `NEEMAN_EMBEDDING_BASE_URL` / `NEEMAN_EMBEDDING_API_KEY` | 可选 Embedding 模型配置 |
| `NEEMAN_VECTOR_BACKEND` / `NEEMAN_QDRANT_URL` / `NEEMAN_QDRANT_COLLECTION` | 可选 Qdrant 向量后端 |
| `NEEMAN_STORAGE_KEY` / `NEEMAN_AUDIT_KEY` / `NEEMAN_MEMORY_KEY` | 任务、审计、记忆的 AES-256-GCM 静态加密密钥 |
| `NEEMAN_REQUIRE_STORAGE_ENCRYPTION` / `NEEMAN_REQUIRE_AUDIT_ENCRYPTION` / `NEEMAN_REQUIRE_MEMORY_ENCRYPTION` | 强制加密开关，设为 `true` 时缺少密钥将 fail-closed |

模型配置优先级：进程环境 / `.env` 中的 `NEEMAN_PROVIDER` 与模型覆盖项优先于 `settings.json`。

### `config/settings.json`

```json
{
  "app": {
    "name": "NE'EMAN",
    "version": "0.1.0",
    "environment": "development"
  },
  "model": {
    "protocol": "openai-compatible",
    "model": "gpt-4o",
    "temperature": 0.7,
    "max_tokens": 4096,
    "timeout": 60,
    "base_url": null
  },
  "runtime": {
    "max_tool_rounds": 8,
    "stream": true,
    "planning_enabled": true,
    "max_plan_steps": 12,
    "max_replans": 2,
    "max_step_attempts": 2,
    "max_parallel_plan_steps": 1,
    "max_plan_step_duration_seconds": 300.0,
    "max_plan_total_duration_seconds": 1800.0,
    "isolate_plan_step_workspaces": false,
    "plan_workspace_root": null
  },
  "security": {
    "default_tool_permission": "require_approval",
    "approval_required_tools": []
  },
  "storage": {
    "database": "data/neeman.db"
  }
}
```

配置约束：

- `api_key`、`token`、`password`、`secret` 等敏感字段不允许写入配置文件。
- 通过 CLI 或 API 修改配置时会进行类型校验并原子保存。
- 修改后的配置在下次 Runtime 启动时生效。
- Provider 凭据通过白名单环境变量设置，仅作用于当前进程，API 只返回是否已配置，不返回值。

## 启动与使用

### 传统交互式 CLI

```bash
uv run python main.py
```

交互命令：

```text
/model
/tasks
/plan TASK_ID
/approve TASK_ID
/reject TASK_ID
/revise TASK_ID STEP_ID 新描述
/resume TASK_ID
/resolve TASK_ID STEP_ID completed|retry [RESULT]
/exit
```

### 统一应用 CLI

在 uv 环境中可使用 `uv run neeman ...`；安装 wheel 后可直接使用 `neeman ...`；也可以始终使用等价形式 `python -m neeman.applications ...`。

```bash
uv run neeman --help
# 或
python -m neeman.applications --help
```

启动 API 与 Web 控制台：

```bash
uv run neeman serve --host 127.0.0.1 --port 8787
```

启动后终端输出访问令牌、API 地址与 Web 控制台地址。Web 地址形如：

```text
http://127.0.0.1:8787/#token=<TOKEN>
```

其他入口：

```bash
# 打开 Web 控制台
python -m neeman.applications web --host 127.0.0.1 --port 8787

# 启动桌面应用（Tk 状态窗口，无桌面环境时回退浏览器）
python -m neeman.applications desktop

# 交互式对话/任务执行
python -m neeman.applications chat "请计算 123 * 456 并报告结果"
```

### CLI 命令参考

| 命令 | 子命令 | 说明 |
|---|---|---|
| `serve` | `--host`、`--port`、`--token` | 启动本地 API + Web 服务 |
| `web` | `--host`、`--port`、`--token` | 启动服务并打开浏览器 |
| `desktop` | `--no-browser`、`--no-native` | 启动桌面入口 |
| `chat` | `[goal]` | 对话或执行任务，交互处理计划/工具审批 |
| `tasks` | `list`、`show`、`create`、`run`、`approve`、`reject`、`revise`、`resolve`、`cancel` | 任务监控与审批 |
| `approvals` | `list`、`approve`、`reject` | 共享工具审批队列 |
| `agents` | `list`、`show`、`register`、`enable`、`disable`、`unregister` | Agent 管理 |
| `config` | `show`、`set`、`secret-set`、`secret-remove` | 配置与凭据管理 |
| `audit` | `list --kind records\|agents\|lifecycle\|applications` | 统一审计查询 |

示例：

```bash
python -m neeman.applications tasks list
python -m neeman.applications tasks show TASK_ID
python -m neeman.applications tasks create "整理项目进展"
python -m neeman.applications tasks approve TASK_ID
python -m neeman.applications tasks reject TASK_ID --reason "范围过大"
python -m neeman.applications tasks cancel TASK_ID

python -m neeman.applications approvals list --history
python -m neeman.applications approvals approve REQUEST_ID
python -m neeman.applications approvals reject REQUEST_ID --reason "不允许"

python -m neeman.applications agents register \
  '{"agent_id":"researcher","name":"Researcher","description":"资料整理"}'
python -m neeman.applications agents disable researcher --reason "维护中"

python -m neeman.applications config show
python -m neeman.applications config set runtime.max_tool_rounds 12
python -m neeman.applications config secret-set NEEMAN_API_KEY sk-...
python -m neeman.applications audit list --kind records --limit 20
```

全局选项：

- `--root ROOT`：指定项目根目录，影响配置与数据路径解析。
- `--config PATH`：指定 `settings.json` 路径。

管理类命令（`config`、`agents`、`audit`、任务查询/审批/取消等）不触发模型调用，可在未配置模型密钥时使用。

## HTTP API

### 认证与约定

- 默认仅允许绑定回环地址；非回环绑定需显式允许。
- `/api/*` 所有请求要求：

```http
Authorization: Bearer <TOKEN>
```

- 请求体必须是 `application/json`，大小限制 1 MiB。
- 响应统一为 JSON；错误格式：

```json
{
  "error": {
    "code": "validation_error",
    "message": "错误说明"
  }
}
```

- 响应包含 `Content-Security-Policy`、`X-Frame-Options: DENY`、`X-Content-Type-Options: nosniff`、`Referrer-Policy: no-referrer` 等安全响应头。

### 接口清单

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 健康状态与模型信息 |
| GET | `/api/overview` | 运行概览 |
| GET | `/api/tools` | 工具目录 |
| GET | `/api/tasks` | 任务列表 |
| POST | `/api/tasks` | 创建任务：`{"goal":"..."}` |
| GET | `/api/tasks/{id}` | 任务详情、计划、观测与审计 |
| GET | `/api/tasks/{id}/audit` | 任务审计记录 |
| POST | `/api/tasks/{id}/run` | 运行任务：`{"background":true}` |
| POST | `/api/tasks/{id}/approve` | 批准计划 |
| POST | `/api/tasks/{id}/reject` | 拒绝计划：`{"reason":"..."}` |
| POST | `/api/tasks/{id}/revise` | 修改步骤：`{"step_id":"...","description":"..."}` |
| POST | `/api/tasks/{id}/resolve` | 核对中断步骤：`{"step_id":"...","completed":true,"result":"..."}` |
| POST | `/api/tasks/{id}/cancel` | 取消任务：`{"reason":"..."}` |
| GET | `/api/approvals` | 待处理工具审批；支持 `include_history=true` |
| POST | `/api/approvals/{id}/decision` | 工具审批：`{"approved":true,"reason":"..."}` |
| GET | `/api/agents` | Agent 列表；支持 `include_disabled=true` |
| POST | `/api/agents` | 注册 Agent |
| GET | `/api/agents/{id}` | Agent 详情与事件 |
| DELETE | `/api/agents/{id}` | 注销 Agent |
| POST | `/api/agents/{id}/enable` | 启用 Agent |
| POST | `/api/agents/{id}/disable` | 禁用 Agent |
| GET | `/api/config` | 读取脱敏配置与凭据状态 |
| PATCH | `/api/config` | 更新非敏感配置 |
| POST | `/api/config/secrets` | 设置白名单 Provider 凭据：`{"name":"...","value":"..."}` |
| DELETE | `/api/config/secrets/{name}` | 移除当前进程凭据 |
| GET | `/api/audit?kind=...` | 统一审计：`records`、`agents`、`lifecycle`、`applications` |

### 调用示例

```bash
TOKEN="启动时输出的访问令牌"

curl -s http://127.0.0.1:8787/api/health \
  -H "Authorization: Bearer $TOKEN"
```

创建并运行任务：

```bash
curl -s -X POST http://127.0.0.1:8787/api/tasks \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"goal":"请计算 123 * 456 并报告结果"}'

curl -s -X POST http://127.0.0.1:8787/api/tasks/TASK_ID/run \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"background":true}'
```

查询待审批工具调用并做决策：

```bash
curl -s http://127.0.0.1:8787/api/approvals \
  -H "Authorization: Bearer $TOKEN"

curl -s -X POST http://127.0.0.1:8787/api/approvals/REQUEST_ID/decision \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"approved":true,"reason":"允许执行"}'
```

## 安全与审计

### 授权与审批

1. 模型生成任务计划后，任务进入 `waiting_approval`。
2. 计划审批绑定任务 ID、计划版本、摘要与动作范围；修改步骤会递增版本并使旧审批失效。
3. 工具执行前由 `ToolPermissionPolicy` 检查权限，再由 `ToolController` 请求用户审批。
4. 工具声明只能收紧权限，不能绕过核心策略；声明为 `deny` 的工具始终拒绝。
5. CLI、Web、Desktop、API 共享同一 `ToolApprovalBroker`，不存在绕过审批的独立执行路径。

### 审计与脱敏

- 计划审批决策、工具审批与执行结果、任务取消、Agent 生命周期变更、应用配置变更均写入统一审计存储。
- 审计写入失败时阻断相关状态变更，避免产生未记录的高风险操作。
- 日志、任务视图、审批参数、配置快照与 Agent 目录均经过统一脱敏。
- 工具调用参数在展示给用户前进行脱敏；审计记录不记录未脱敏凭据。

### 凭据与存储

- 凭据仅从环境变量或 `.env` 读取；禁止进入 `settings.json`。
- Provider 凭据设置接口仅允许白名单变量，仅修改当前进程环境，不落盘、不回显。
- 任务与审计支持 SQLite 持久化、任务租约、心跳续约与中断恢复。
- 可选 AES-256-GCM 加密与 KMS 密钥提供器，支持强制加密 fail-closed。
- 沙箱严格执行工具声明的隔离要求；不满足时拒绝执行。

### 本地应用边界

- API 默认仅监听回环地址，强制 Bearer Token 鉴权，不启用跨域放行。
- Web 控制台不依赖外部 CDN，令牌保存在 `sessionStorage`。
- Desktop 与 Web 仅作为界面层，复用统一 API 与服务，不包含独立权限逻辑。

## 扩展开发

### 注册自定义工具

```python
from neeman.tools.base import ToolDefinition, ToolResult
from neeman.tools.registry import ToolRegistry


def handler(arguments):
    return ToolResult(success=True, output=arguments["value"].upper())


registry = ToolRegistry()
registry.register(
    ToolDefinition(
        name="uppercase",
        description="Convert text to uppercase.",
        parameters={
            "type": "object",
            "properties": {"value": {"type": "string"}},
            "required": ["value"],
            "additionalProperties": False,
        },
        handler=handler,
        risk_level="low",
        side_effects=[],
        declared_permission="allow",
        idempotent=True,
        timeout_seconds=10.0,
    )
)
```

### 使用声明式工具 SDK

```python
from neeman.tools.sdk import custom_tool


@custom_tool(
    name="word_count",
    description="Count words in text.",
    parameters={
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
        "additionalProperties": False,
    },
    risk_level="low",
    side_effects=[],
    timeout_seconds=5.0,
    idempotent=True,
    permission="allow",
)
def word_count(arguments):
    return len(arguments["text"].split())
```

### 使用 ApplicationService

```python
import asyncio

from neeman.applications import ApplicationService
from neeman.config.paths import PathManager
from neeman.config.settings import Settings


async def main():
    service = ApplicationService.create(
        path_manager=PathManager(),
        settings=Settings(),
    )
    try:
        task = await service.tasks.create_task("请计算 123 * 456 并报告结果")
        snapshot = await service.tasks.run_task(task["task_id"])
        if snapshot["status"] == "waiting_approval":
            service.tasks.approve_task(task["task_id"])
            snapshot = await service.tasks.run_task(task["task_id"])
        print(snapshot["status"])
    finally:
        await service.close()


asyncio.run(main())
```

### 注册 Agent

```python
from neeman.agents.models import AgentProfile
from neeman.agents.registry import AgentRegistry

registry = AgentRegistry()
registry.register(
    AgentProfile(
        agent_id="researcher",
        name="Researcher",
        description="收集并整理资料",
        capabilities=("research", "summarize"),
        tags=("team", "docs"),
        allowed_tools=("web_search", "summarize"),
        allowed_agents=("writer",),
    ),
    actor="developer",
)
```

### 扩展点

| 扩展类型 | 入口 | 说明 |
|---|---|---|
| 自定义工具 | `ToolDefinition` | 直接注册到 `ToolRegistry` |
| 声明式工具 | `neeman.tools.sdk.custom_tool` / `ToolManifest` | 强制声明权限、风险、副作用、超时、幂等 |
| 外部 MCP 工具 | `neeman.tools.mcp.McpToolManager` | 通过 stdio JSON-RPC 连接 MCP Server |
| 本地插件 | `neeman.tools.plugins.PluginManager` | 目录内 `plugin.json` + Python 入口模块 |
| 多智能体 | `AgentRegistry` / `TaskDelegationManager` | Agent Profile、隔离、委派与协作 |
| 记忆与知识 | `MemoryManager` / `DocumentIngestor` | 作用域记忆、共享、检索、RAG、文档摄取 |
| 模型适配 | `neeman.models.provider.ModelProvider` | 实现统一 Provider 协议接入新模型 |
| 应用入口 | `ApplicationService` | 统一服务层，供自定义 UI 或集成调用 |

## 模型与工具协议

### 模型调用

`ModelGateway` 提供：

- `generate(request)`：统一模型生成接口。
- `generate_turn(messages, tools, ...)`：带工具调用的单轮响应。
- `generate_with_usage(...)` / `stream(...)`：按协议提供用量与流式传输。
- `get_model_info()`：返回当前协议、模型与能力信息。

内部消息统一使用协议无关的 `ChatMessage`，协议差异由 Provider Adapter 处理。

### 工具结果

工具执行结果统一为 `ToolCallResult`，状态包括：

`pending`、`approved`、`running`、`succeeded`、`failed`、`rejected`、`timed_out`、`cancelled`。

工具调用关联 `task_id` 与 `tool_call_id`，相关控制事件与执行记录写入统一审计存储。
