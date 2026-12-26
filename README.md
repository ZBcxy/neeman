


[image](aether-agent\assets\Aether Agent .png)
\<p align="center">   \<strong>Plan · Execute · Accomplish\</strong> \</p>

\<p align="center">   A Modular, Autonomous, Model-Agnostic Agent Platform \</p>

\<p align="center">
&#x20; 下一代通用智能体平台：让 AI 不只是理解和回答，更能够规划、执行、学习和完成任务。
\</p>

---

## 1. Introduction

**Aether Agent** 是一个面向未来的通用智能体平台（General-Purpose Agent Platform）。

我们的目标不是构建一个简单的 AI Chatbot，也不是将大语言模型与若干工具简单组合，而是构建一套独立、可扩展、可控制、可持续演进的智能体运行基础设施。

Aether 希望让 AI 从传统的对话式交互，逐步发展为真正具备任务理解、自主规划、工具调用、环境交互、状态管理、记忆和持续执行能力的智能体。

用户不应该只告诉 AI 应该回答什么，还应该能够告诉 AI 希望完成什么目标。

Aether 负责理解目标、制定计划、选择能力、执行任务、观察结果、处理异常，并持续推进任务，直到完成目标或明确报告无法完成的原因。

我们希望构建的不只是一个 Agent，而是一个能够承载多种 Agent、工具、模型和专业能力的统一平台。

## 2. Vision & Mission

### Vision

构建一个开放、通用、模型无关、工具无关的智能体基础平台。

让开发者、个人用户和企业能够在统一的运行环境中创建、部署、管理和使用不同类型的智能体。

### Mission

让智能体真正具备完成任务的能力，而不只是生成内容。

Aether 致力于解决当前智能体开发和使用中的几个核心问题：

- 不同模型之间缺乏统一的运行接口。
- 智能体缺乏稳定、可持续的任务执行能力。
- 工具调用与权限控制缺乏统一管理。
- 长期记忆和上下文管理不够完善。
- 智能体难以处理复杂、多步骤和长时间运行的任务。
- 不同智能体之间缺乏统一的协作机制。
- 开发者需要重复构建 Runtime、工具系统、记忆系统和执行基础设施。
- 本地环境、云端模型和外部工具之间缺乏统一的管理方式。

Aether 希望通过统一的 Agent Runtime 和模块化架构解决这些问题。

## 3. Core Philosophy

Aether 的设计建立在以下核心理念之上。

### 3.1 Model Agnostic

模型无关、供应商无关、协议驱动。

Aether 识别 API 协议和接口能力，不识别或绑定模型厂商，也不维护固定的模型型号白名单。

通过 Model Gateway 的协议 Adapter 接入模型服务。只要服务实现受支持的 API 协议，用户提供正确的 Endpoint、认证配置和 Model ID，Aether 就可以尝试连接；新增兼容模型或厂商不需要修改 Runtime 或核心代码。

当前协议范围：

- **OpenAI-compatible**：云端 API、本地服务和自托管推理端点共用通用适配器。
- **Anthropic Messages API**：通过原生协议适配器接入。
- **其他协议**：需要实现独立 Adapter，并保持统一的 Model Gateway 接口。

Model ID 由用户配置或服务端提供，不在 Aether 中维护厂商型号清单。

#### Model Gateway configuration

通过环境变量配置通用端点：

```dotenv
AETHER_ADAPTER=openai_compatible
AETHER_API_KEY=your-api-key
AETHER_MODEL=your-model-id
AETHER_BASE_URL=https://your-endpoint.example/v1
```

本地 OpenAI-compatible 服务可以省略 API Key，但必须配置自定义 `AETHER_BASE_URL`。Aether 会向 SDK 提供仅用于满足客户端初始化的本地占位值，不会把它当作真实凭据。

原有配置继续兼容：

- `AETHER_PROVIDER=openai` 映射到 `openai_compatible`。
- `AETHER_PROVIDER=deepseek` 保留 DeepSeek 历史 endpoint 和环境变量映射。
- `AETHER_PROVIDER=anthropic` 选择 Anthropic Messages API。
- `OPENAI_*`、`DEEPSEEK_*`、`ANTHROPIC_*` 凭据、模型和 endpoint 变量继续作为旧配置别名。
- 通用的 `AETHER_ADAPTER`、`AETHER_API_KEY`、`AETHER_MODEL`、`AETHER_BASE_URL` 优先于旧别名。

#### Capability detection and validation

协议能够表达某项能力，不代表某个具体模型一定实现该能力。Gateway 将协议能力与模型声明分开报告：

- `tool_calling`、`streaming`、`structured_output` 分别报告协议支持情况和模型声明情况。
- 未配置的模型能力初始显示为 `unknown`；成功完成对应功能请求后会标记为 `runtime_validation`，不会通过模型名称猜测能力。
- 可在 `config/settings.json` 的 `model.capabilities` 中显式声明模型能力，例如：

```json
{
  "model": {
    "adapter": "openai_compatible",
    "model": "your-model-id",
    "capabilities": {
      "tool_calling": true,
      "streaming": true,
      "structured_output": true
    },
    "strict_capabilities": false
  }
}
```

- 将 `strict_capabilities` 设为 `true` 时，只有显式声明为 `true` 的能力才允许使用。
- 对未知能力，非严格模式允许发起请求；如果端点以不支持该功能的 HTTP 400/404/422 响应拒绝请求，Gateway 会转换为明确的 `CapabilityError`。
- 当前 OpenAI-compatible Adapter 实现 JSON Schema Structured Output；Anthropic Adapter 对该能力明确报告不支持，不做静默降级。

能力报告是协议声明、用户配置和实际请求验证的组合。Aether 不会通过模型名称猜测能力，也不会为了“探测”能力而自动发送额外的计费请求。

模型可以替换，端点可以迁移，智能体的核心运行机制不应该因此重写。

### 3.2 Tool Agnostic

工具无关。

工具不应该被硬编码到 Agent Runtime 中。

通过统一的 Tool Registry、Tool Protocol 和 Tool Executor 管理工具的注册、发现、调用、执行和结果返回。

未来支持：

- 内置工具
- 自定义 Python 工具
- 外部命令和系统工具
- MCP 工具
- 第三方插件
- 专业领域工具
- 远程工具服务

### 3.3 Task Agnostic

任务无关。

Aether 不应该只适用于某一类任务。

无论是文件处理、代码开发、信息检索、数据分析、自动化操作，还是复杂的多步骤工作流，都应该由统一的智能体运行时承载。

专业能力通过工具、技能、插件和专业智能体扩展，而不是将整个 Runtime 限制在某个具体领域。

### 3.4 Independent Memory

记忆独立。

记忆不应该完全依赖模型上下文窗口。

Aether 将记忆系统作为独立基础设施设计，使智能体能够逐步具备：

- 短期任务记忆
- 会话上下文记忆
- 长期记忆
- 用户偏好记忆
- 工作空间记忆
- 任务历史
- 知识检索与 RAG

记忆系统应具备独立存储、检索、更新、隔离和生命周期管理能力。

### 3.5 Runtime Controlled

运行时自主可控。

Agent Runtime 是 Aether 的核心。

模型负责理解和推理，但不直接拥有系统权限。

任务规划、工具选择、权限检查、执行控制、结果验证和状态管理由 Runtime 统一协调。

智能体不能因为模型提出了某个操作，就自动获得执行该操作的权限。

### 3.6 Security First

安全优先。

安全不是一个附属功能，而是 Aether 的基础设计原则。

Aether 将安全要求贯穿架构设计、模块开发、工具执行、数据管理、测试和发布流程。

核心要求：

- 最小权限原则。
- 默认拒绝。
- 纵深防御。
- 不信任未经验证的模型输出。
- 不允许未经授权的工具执行。
- 敏感信息保护。
- 用户、会话和工作空间隔离。
- 安全操作可审计。
- 关键安全控制必须具有可验证证据。

Aether 的长期目标是建立完整的 Security Assurance 安全保障体系。

## 4. Product Architecture

Aether 采用模块化单体架构（Modular Monolith），在保证模块边界清晰的同时，避免早期不必要的微服务复杂度。

对于具有较高权限的执行能力，采用独立进程隔离。

整体划分为三个层次。

### 4.1 Agent Core

智能体核心层。

负责智能体的核心运行逻辑。

主要组成：

| 模块                | 职责             |
| ----------------- | -------------- |
| Agent Runtime     | 智能体生命周期与执行调度   |
| Planning Engine   | 目标理解、任务规划和计划管理 |
| Context Manager   | 上下文构建与管理       |
| Memory System     | 长短期记忆和知识管理     |
| Model Gateway     | 统一模型接入         |
| Tool Registry     | 工具注册与发现        |
| Tool Controller   | 工具调用控制         |
| Permission System | 身份、权限和策略控制     |
| State Manager     | 任务与执行状态管理      |

### 4.2 Execution Infrastructure

执行基础设施层。

负责将智能体的决策转换为受控的实际操作。

主要组成：

| 模块                 | 职责                    |
| ------------------ | --------------------- |
| Tool Executor      | 工具执行                  |
| Execution Protocol | Runtime 与 Executor 通信 |
| Workspace          | 文件和工作空间管理             |
| Process Manager    | 子进程管理                 |
| Sandbox            | 隔离执行环境                |
| Audit System       | 执行审计和安全事件记录           |

Runtime 与高权限执行器分进程运行，避免模型推理和工具执行直接共享不必要的系统权限。

### 4.3 Application Layer

应用层。

为不同用户和使用场景提供统一入口。

| 产品形态    | 目标           |
| ------- | ------------ |
| Desktop | 完整的桌面智能体工作环境 |
| CLI     | 面向开发者和自动化工作流 |
| Web     | 浏览器访问和远程管理   |
| API     | 为第三方应用提供集成接口 |

不同入口共享统一的 Agent Runtime 和核心服务，而不是分别实现一套智能体逻辑。

## 5. Agent Execution Lifecycle

Aether 的核心运行模式是一个持续的任务执行闭环。

```text
                  User Goal
                      |
                      v
               Goal Understanding
                      |
                      v
                 Planning
                      |
                      v
              Capability Selection
                      |
                      v
               Permission Check
                      |
                      v
                Tool Execution
                      |
                      v
               Result Observation
                      |
                      v
                 Evaluation
                      |
             +--------+--------+
             |                 |
          Continue           Complete
             |                 |
             v                 v
          Replanning        Final Result
             |
             +----> Planning
```

核心过程：

1. 接收用户目标。
2. 理解目标和任务约束。
3. 制定执行计划。
4. 选择模型、工具和其他能力。
5. 检查执行权限。
6. 执行任务。
7. 观察工具和环境返回结果。
8. 评估任务进度。
9. 根据结果继续执行、调整计划或结束任务。
10. 保存必要的状态和记忆。

这意味着 Aether 的 Runtime 不只是一个模型请求转发器，而是整个智能体的执行控制中心。

## 6. Multi-Agent & Agent Ecosystem

Aether 的长期定位不仅是单智能体运行环境，还包括多智能体和专业智能体生态。

未来可以支持：

- 通用 Agent
- Coding Agent
- Research Agent
- Data Analysis Agent
- Automation Agent
- Security Agent
- 自定义专业 Agent

不同 Agent 可以拥有不同的：

- 系统指令
- 模型配置
- 工具权限
- 记忆空间
- 工作空间
- 执行策略
- 专业技能

多智能体之间通过统一通信与任务协作机制进行协作。

平台负责统一管理身份、权限、任务分配和执行边界。

专业 Agent 不应该各自重新实现一套底层运行时，而应该建立在统一平台之上。

## 7. Local-First & Hybrid Execution

Aether 采用本地优先、云端协同的设计方向。

### Local Execution

优先利用本地计算资源和操作系统能力。

优势：

- 用户能够控制本地数据。
- 能够访问本地文件和工具。
- 能够使用本地部署模型。
- 能够执行本地自动化任务。
- 降低对云端服务的依赖。

### Cloud Integration

根据任务需求接入云端模型和服务。

优势：

- 使用更强大的模型。
- 扩展远程计算能力。
- 支持远程服务和协作。
- 适应不同的任务规模。

### Hybrid Execution

本地与云端并不是互斥的。

Aether 将逐步实现统一的资源管理和执行策略，让用户根据任务、安全要求和资源情况选择执行方式。

敏感数据不应未经授权就发送到外部服务。

## 8. Technology Stack

Aether 采用混合技术架构。

### Core Runtime

- Python
- AsyncIO
- Pydantic
- FastAPI
- Typer

负责 Agent Runtime、模型接入、任务管理、配置、工具管理和服务接口。

### High-Privilege Execution

- Rust

负责高权限执行基础设施和需要更强安全边界的底层能力。

### Desktop

- Tauri 2
- React
- TypeScript
- Vite

提供原生桌面应用和跨平台界面基础。

### CLI

- Python
- Typer

提供命令行入口、自动化操作和开发者接口。

### Web

- React
- TypeScript
- Vite
- FastAPI

提供 Web 管理与交互入口。

### Storage & Infrastructure

规划采用：

- PostgreSQL：结构化数据和持久化状态。
- Redis：缓存、临时状态和任务协调。
- Qdrant：向量检索与语义记忆。
- Docker：可选的隔离执行与部署基础设施。

具体组件将根据模块需求逐步引入，而不是在早期强制增加所有基础设施依赖。

## 9. Development Strategy

Aether 采用 Hybrid 开发模式：

**核心能力自主研发，外围生态优先利用成熟开源技术。**

这样既能保证核心架构、运行时、安全机制和关键控制能力由项目自主掌握，也能避免重复开发已经成熟的基础设施。

主要开发原则：

1. 核心架构自主设计。
2. 模块职责明确。
3. 接口统一。
4. 依赖可替换。
5. 测试先行。
6. 安全优先。
7. 跨平台设计。
8. 避免过早微服务化。
9. 保持可扩展性。
10. 优先保证工程质量。

## 10. Security Assurance

安全保障是 Aether 的长期核心工程之一。

我们将建立独立的 Aether Security Assurance 体系，覆盖：

- 威胁建模
- 架构安全审查
- 代码安全审查
- 自动化安全测试
- 权限与执行安全验证
- 密钥和敏感数据保护
- 依赖与供应链安全
- 安全问题追踪
- 修复与复核
- 安全发布门禁

所有模块都必须具有明确的安全审计状态。

安全问题不能仅仅通过增加测试数量来判断是否解决，必须有明确的修复和验证证据。

Aether 不会把安全当成开发结束后的附加步骤。

## 11. Project Roadmap

Aether 将分阶段建设。

### Phase 1 — Core Runtime

建立智能体运行基础。

- [x] Agent Runtime 基础
- [x] Model Gateway 基础
- [x] Tool Registry
- [x] Tool Executor 基础
- [x] Tool Calling Loop
- [x] Tool Permission Policy 基础
- [x] Tool Audit 基础
- [x] Configuration System 基础
- [x] Logging 与 Secret Redaction 基础

Phase 1 的模块清单表示基础组件已经存在；完成 Phase 1 还要求它们在应用启动、模型调用、工具执行、审计和日志链路中正确集成，并由仓库内可复现的测试覆盖。

**Phase 1 集成验收边界：**
- 配置优先级：`config/settings.json` 提供 typed defaults；`.env` / 进程环境中的 `AETHER_PROVIDER` 覆盖供应商，匹配供应商的 `*_MODEL` 与 `*_BASE_URL` 覆盖模型名和地址；API Key 只从环境变量或 `.env` 读取，不进入 JSON。
- Runtime 使用已加载的 typed settings；模型凭据只通过 SecretManager 提供。
- Model Gateway 不在 import 时修改进程环境，并遵循配置与环境变量覆盖规则。
- 空 Tool Registry 可以被显式保留，不会意外注入内置工具。
- 所有工具调用都经过权限策略；拒绝和失败也进入审计记录。
- 工具结果、异常和审计错误在返回或持久化前经过 Secret Redaction。
- CLI 默认接入 SQLite Tool Audit 和受保护的日志输出。
- 工具审计记录关联 task ID、tool-call ID 和 execution ID。
- 测试文件由 Git 跟踪，CI 在 Windows/Linux 与 Python 3.11/3.12 上运行。

**明确的后续阶段边界：** 当前同步工具的 timeout 只能停止等待，不能终止已运行的线程或撤销其副作用。需要强制终止和副作用隔离的高权限工具必须等待后续专门的进程级执行隔离工作，不得将线程 timeout 当作安全沙箱。

### Phase 2 — Model Connectivity & Protocol Gateway

建立协议驱动、模型无关的模型接入层。

- [x] OpenAI-compatible 协议适配（云端、本地和自托管端点）
- [x] Anthropic Messages API 原生适配
- [x] 任意配置 Model ID，不维护厂商型号白名单
- [x] 通用 Endpoint、API Key、Model ID 配置
- [x] 旧 Provider 环境变量向后兼容
- [x] Tool Calling、Streaming、Structured Output 能力报告与请求前验证
- [x] 对端点明确拒绝的能力返回标准 CapabilityError
- [x] Structured Output JSON Schema 响应验证
- [x] Mock 与本地 OpenAI-compatible HTTP 服务集成测试
- [x] 协议扩展、配置优先级和能力边界文档

Phase 2 不声称所有模型都支持相同能力。具体模型的能力在未声明或未验证前保持 unknown；新的 API 协议通过新增 Adapter 扩展，不修改 Runtime。

### Phase 3 — Agent Intelligence

增强智能体自主执行能力。

- [ ] Planning Engine
- [ ] 复杂任务分解
- [ ] 动态任务调整
- [ ] 执行状态恢复
- [ ] 长时间任务管理
- [ ] 结果验证与自我纠错

### Phase 4 — Memory & Knowledge

建立独立记忆与知识体系。

- [ ] Short-term Memory
- [ ] Long-term Memory
- [ ] Persistent Context
- [ ] Semantic Retrieval
- [ ] RAG
- [ ] Memory Isolation
- [ ] Memory Lifecycle Management

### Phase 5 — Tool Ecosystem

扩展工具和能力生态。

- [ ] MCP Integration
- [ ] Plugin System
- [ ] Custom Tool SDK
- [ ] Tool Sandbox
- [ ] Tool Lifecycle Management
- [ ] Capability Discovery

### Phase 6 — Multi-Agent

建立多智能体协作能力。

- [ ] Agent Registry
- [ ] Agent Communication
- [ ] Task Delegation
- [ ] Agent Collaboration
- [ ] Shared Task Coordination
- [ ] Agent Isolation

### Phase 7 — Applications

完善多端产品。

- [ ] Desktop Application
- [ ] CLI Application
- [ ] Web Application
- [ ] Unified API
- [ ] Configuration Management
- [ ] Task Monitoring
- [ ] Agent Management

### Phase 8 — Production & Ecosystem

面向生产环境和开放生态。

- [ ] CI/CD
- [ ] Automated Build
- [ ] Cross-platform Packaging
- [ ] Plugin Distribution
- [ ] Agent Marketplace
- [ ] Enterprise Integration
- [ ] Production Deployment

以上是长期路线图，不代表所有功能已经实现或进入开发。

## 12. Project Status

Aether 当前处于核心 Runtime 与安全基础建设阶段。

已经建立的能力包括：

- Python Agent Runtime
- Model Gateway
- Tool Registry
- Tool Executor
- Tool Calling Loop
- Tool Permission Policy
- Tool Audit
- Configuration System
- Logging System
- Secret Redaction
- Windows ACL 管理与验证基础

后续重点是完善安全保障体系，审计并加固现有模块，再逐步推进规划、记忆、Workspace、多智能体和多端应用。

**项目状态以实际代码、测试和审计记录为准。路线图中的计划功能不代表当前可用。**

## 13. Design Principles for the Future

Aether 的长期演进必须坚持：

- 不绑定单一模型。
- 不绑定单一工具生态。
- 不绑定单一任务领域。
- 不把记忆能力完全交给模型。
- 不让模型直接拥有不受控的系统权限。
- 不以牺牲安全性换取功能数量。
- 不为追求微服务而过早增加架构复杂度。
- 不让不同应用入口产生重复的核心逻辑。
- 不允许缺乏验证的安全声明。
- 不断保持模块化、可替换、可扩展和可维护。

## 14. Philosophy

我相信，AI 的未来不应该只停留在对话。

真正有价值的智能体，应该能够理解目标、制定计划、使用工具、操作环境、处理异常、积累经验，并最终完成任务。

Aether 希望为这种智能体提供一个可靠的运行基础。

它不应该只是一个模型的外壳，而应该是一个真正独立、开放、可控、可持续发展的智能体平台。

---

\<p align="center">
&#x20; \<strong>AETHER AGENT\</strong>
\</p>

\<p align="center">
&#x20; Plan · Execute · Accomplish
\</p>

\<p align="center">
&#x20; Build the Foundation for Autonomous Intelligence.
\</p>
