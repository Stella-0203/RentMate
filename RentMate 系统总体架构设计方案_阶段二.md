# RentMate 系统总体架构设计方案（阶段二）

**文档性质**：阶段二架构设计稿。§10.2 所列架构基线为已确认约束；其余技术细节与版本建议供项目组审查，不擅自视为已确认决定。不修改冻结业务文档与阶段一领域模型。
**核查日期**：2026-11-19。**依据**：总纲 V1.2、产品设计 V1.2、需求分析 V1.2、阶段一《领域模型设计说明（收敛稿）》、《系统设计与数据库设计说明书开发主线》。

> 说明：按本轮任务要求，技术栈与部署建议一并给出；在正式《系统设计说明书》中，这两部分可在阶段 6 复核细化，不影响本稿的架构形态、模块边界与依赖方向。
>
> **修订记录（阶段二同步修订，2026-11-21）**：§6.5.3 领取条件补 `attempt<max_attempts`；§6.5.5 重试采用总执行次数语义（含首次）与退避 30/60；§6.5.6 幂等键重构（`enqueue_key`/`dedupe_key`/`content_hash` 三键分工）；§6.5.8 统一后台任务表（含 `cleanup_material_file`）与按任务类型分支的目标检查。

---

## 1. 设计依据与约束

### 1.1 已确认输入（直接继承，不重新讨论）

- **业务范围**：候选房源之后的信息管理；两条链路——A 材料→确认→看房→比较，B 沟通→承诺审核→十项合同核对；不做搜索、抓取、代签、法律结论。
- **领域模型**：23 个对象；α 统一信息项（档案路径）；确认状态四态＋差异状态＋来源可用性三维；ExtractedClaim 分诊路径；Material 计划级归属＋MaterialLink；DifferenceRecord；多条件兄弟信息项。
- **已确认规则**：G2/G5/G8、I1–I8、D1/D3/D5/D6、D-93～D-102、D-100 承诺对照资格分档。
- **未决事项**：B′（材料替换 P0/P1）、C6 比较状态映射、删除/计划生命周期、需求历史。

### 1.2 工程约束

| 约束 | 内容 | 对架构的影响 |
|---|---|---|
| 团队 | 3 人，Python 基础，有前端与 Agent 经验，后端工程经验有限 | 模块化单体；少框架；显式约定；避免分布式 |
| 周期 | 3–4 周 | 先跑通两条链路；T0 骨架与部署优先；不做微服务/复杂 CI |
| 部署 | **局域网可访问**（2026-11-26 确认：本地 Compose，不采购服务器/域名、不备案） | 单机 Docker Compose；Alpha 阶段仅需校园网内访问 |
| 模型 | 已有大模型 API 额度 | OpenAI 兼容接入；超时/重试/降级 |
| 目标 | 课程设计文档＋可演示系统 | 架构可讲清、可分工、可测试 |

### 1.3 非目标

微服务、Kubernetes、事件驱动架构、多租户、OCR/扫描件识别、区域推荐、复杂报告导出、自动签约、法律结论、跨计划素材库、字段级隐私擦除（均不在 P0）。

---

## 2. 架构设计原则

1. **模块化单体优先**：一个可部署后端单元，内部按业务模块分治；模块边界靠代码组织与接口纪律，不靠网络边界。
2. **分层但不堆抽象**：API → 应用服务 → 领域 → 基础设施；只在外部边界（LLM、文件、认证）使用端口/适配器。
3. **领域对象 ≠ 数据库表 ≠ 代码类 ≠ 独立服务**：23 个领域对象是业务概念；数据库表在阶段 4 决定；模块不是微服务。
4. **业务状态与执行状态分离**：正式业务状态只存业务表；AgentJob 状态只存任务表；LLM 上下文不落业务库。
5. **用户确认是唯一入档入口**：Agent 只产出候选/条目/建议，不持有数据库写权限，不改变确认状态与基线。
6. **状态机只在真有生命周期处引入**：信息项、材料处理、提取条目、问题；比较结果是快照，看房/沟通记录无状态机。
7. **规则集中在领域层**：API 只做认证/校验/路由；应用服务编排用例与事务；领域服务维护不变量；仓储只做持久化。
8. **先可运行，再可扩展**：P0 用单库、单队列、单机；预留 LLM、存储、任务队列的替换接口，不提前实现。

---

## 3. 整体架构形态

### 3.1 结论

采用 **模块化单体（Modular Monolith）＋ 分层架构 ＋ 轻量 DDD ＋ 边界端口/适配器**：

- 前后端分离：Vue 3 SPA＋FastAPI JSON API。
- 后端一个进程（API）＋一个后台 worker（同一代码库，不同入口）；共享一个 PostgreSQL。
- 模块内部：`api`（路由）→ `application`（用例）→ `domain`（实体/值对象/领域服务/状态机）← `infra`（仓储/外部适配器）。目录按模块复杂度组织，**不强制每个模块都具备四层子目录**；简单模块可以只有 `api + service + repository`。
- 模块之间：只通过**公开应用服务接口/DTO**调用，不直接访问对方仓储或 ORM 模型。
- **端口由应用层定义、适配器由基础设施实现**：应用层公共包 `app/ports` 定义 `LlmPort`、`StoragePort`、`AuthPort`；`agent` 模块提供 `LlmPort` 的实现（Pydantic AI 适配器）。领域层不依赖 `agent`、Pydantic AI 或任何模型 SDK。

### 3.2 设计方法比较

| 方法 | 解决什么 | 本项目的采用方式 | 不采用的部分 |
|---|---|---|---|
| 分层架构 | 隔离接口、编排、规则、持久化 | 四层；依赖向内 | 不搞每层一个项目/包 |
| 模块化单体 | 业务边界、并行开发、避免大泥球 | **12 个业务模块＋1 个 shared**，单库单进程 | 不做独立服务/独立库 |
| 轻量 DDD | 复杂规则（状态、来源、差异）集中表达 | 实体＋值对象＋领域服务＋仓储接口；不引入聚合根/领域事件/事件溯源 | 不做完整 DDD 战术套件 |
| 端口与适配器 | 替换 LLM/存储/认证 | 仅 3 个端口：`LlmPort`、`StoragePort`、`AuthPort` | 不给每个模块造端口 |

**为什么不做微服务**：3 人/3–4 周，无独立伸缩与独立发布需求；分布式事务、服务发现、链路追踪的复杂度远大于收益。
**为什么不做纯事务脚本**：I1–I8、G5、D1/D5/D6 的规则若散落在路由/服务/SQL 中，必然重复且难测。
**为什么不做完整 DDD**：没有多聚合一致性、没有事件驱动需求；聚合根/领域事件会显著增加学习与代码量。

### 3.3 系统总体架构图

```mermaid
flowchart TB
  subgraph Client["客户端"]
    WEB["Vue 3 SPA<br/>桌面 / 移动浏览器"]
  end
  subgraph Edge["接入层"]
    NGX["Caddy / Nginx<br/>静态资源 + 反向代理 + TLS"]
  end
  subgraph App["应用层（单体，可水平扩展）"]
    API["FastAPI API<br/>认证、校验、路由、错误映射"]
    APP["应用服务<br/>用例编排、事务边界"]
    DOM["领域服务<br/>状态机、规则、不变量"]
    AGT["AgentGateway<br/>LlmPort 适配器<br/>结构化输出、校验、重试、审计"]
    WRK["Worker<br/>AgentJob 轮询执行"]
  end
  subgraph Infra["基础设施层"]
    REPO["Repository<br/>SQLAlchemy"]
    DB[("PostgreSQL<br/>业务数据 + AgentJob + 审计")]
    FS[("文件存储<br/>本地卷 / S3 兼容")]
    LLM["大模型 API<br/>OpenAI 兼容"]
  end
  WEB --> NGX --> API --> APP --> DOM
  APP --> REPO --> DB
  APP --> AGT --> LLM
  APP --> FS
  WRK --> DB
  WRK --> APP
```

**读图**：同步请求走 API→应用→领域→仓储；耗时提取走 AgentJob→Worker→应用服务→`LlmPort`→AgentGateway→LLM，结果经应用服务落库；文件只经 StoragePort 访问。AgentGateway 是 `LlmPort` 的适配器实现，不是业务模块直接依赖的对象。

---

## 4. 模块划分与职责

### 4.1 模块清单

共 **12 个业务模块＋1 个 `shared` 共享模块**；`shared` 不计入业务模块数。模块目录按复杂度组织，不强制四层齐全。

| 模块 | 拥有（数据/规则） | 不负责 | 对外公开服务 |
|---|---|---|---|
| `identity` | User、会话/令牌、演示账号、admin 角色 | 业务数据 | `AuthService`、`CurrentUser`、`require_owner` |
| `planning` | RentalPlan、Requirement、需求快照 | 房源/材料 | `PlanService`、`RequirementQuery` |
| `property` | Property、四态、归属校验 | 档案内容 | `PropertyService`、`PropertyAccess` |
| `archive` | Material、MaterialLink、InformationItem、SourceAssertion、InformationHistory、DifferenceRecord、信息项目录常量、信息项状态机 | 沟通/看房记录本身 | `ArchiveService`、`ItemQuery`、`ConflictService` |
| `viewing` | ViewingRecord、ViewingChecklist、ViewingObservation | 提取条目处置 | `ViewingService` |
| `communication` | CommunicationRecord、CommunicationVersion | 提取条目处置 | `CommunicationService` |
| `extraction` | ExtractedClaim、处置状态机、去重对齐 | 正式档案确认 | `ClaimService`、`ClaimQuery` |
| `verification` | VerificationTask、VerificationItem、十项常量 | 合同法律判断 | `VerificationService` |
| `issue` | Issue、IssueLog、三态 | 信息项状态 | `IssueService`、`IssueQuery` |
| `comparison` | ComparisonPlan、ComparisonDimension、ComparisonResult、过期判定 | C6 映射规则本身 | `ComparisonService`、`ComparisonQuery` |
| `agent` | AgentJob、提示词版本、`LlmPort` 适配器（AgentGateway）、输出 Schema | 业务状态与确认 | `LlmPort` 实现、`JobService` |
| `admin` | 演示数据种子、用户管理、任务监控、审计查询 | 查看用户材料内容 | `AdminQuery`、`DemoService` |
| `shared` | 错误类型、分页、时钟、ID、事务、存储端口 | 业务规则 | 基础设施工具 |

### 4.2 边界要点

- `archive` 是核心模块，但不反向依赖 `extraction`/`verification`/`comparison`；它只提供“创建候选/断言、读取有效信息、执行状态转换”的公开服务。
- `extraction` 同时被沟通与看房使用：它拥有 ExtractedClaim，依赖 `communication`/`viewing` 读取来源，依赖 `archive` 创建信息项与断言，依赖 `issue` 创建问题。
- `verification` 依赖 `property`（归属校验）、`archive`（档案值）与 `extraction`（已审核承诺条目），不直接查对方表。
- `comparison` 依赖 `property`（参与房源归属）、`planning`（需求快照）、`archive`（有效信息）、`issue`（未处理问题），结果是快照，不回写档案。
- `issue` 依赖 `property` 做归属校验；对档案、看房、材料的依据以 ID/引用关联，不反向依赖这些模块。
- `agent` 不被业务领域模块依赖：应用层定义 `LlmPort`，`agent` 模块实现该端口；应用服务只依赖 `LlmPort` 抽象。仅 `admin` 为任务监控读取 `agent` 的任务元数据。Agent 不 import `archive` 的仓储，也不持有业务 DB Session。

### 4.3 建议的三人分工（按模块，不按层）

| 角色 | 主责模块 | 交叉职责 |
|---|---|---|
| A（后端核心） | `archive`、`extraction`、`agent` | 信息项状态机、来源追溯、Agent Schema |
| B（业务后端） | `communication`、`viewing`、`verification`、`issue` | 承诺处置、合同十项、看房入档 |
| C（前端＋集成） | `planning`、`property`、`comparison`、`admin`、前端 | 页面/交互、演示数据、部署与联调 |

> 分工是建议，不是项目决策；实际按成员熟悉度调整。每人对自己模块的迁移与测试负责，跨模块改动需另一人 review。

---

## 5. 模块依赖与交互

### 5.1 依赖规则

1. **允许**：模块 A 的 `application` 调用模块 B 的公开 `application`/`query` 接口；使用 B 的公开 DTO。
2. **禁止**：跨模块 import 对方 `infra`/ORM 模型；跨模块直接写对方表；在路由里拼 SQL。
3. **共享内核最小化**：`shared` 只放错误、分页、时钟、ID、事务、端口，不放业务规则。
4. **事务**：一个用例一个事务；`extraction` 入档（信息项＋断言＋条目引用）在同一事务内完成；跨模块写通过应用服务编排，不引入分布式事务。
5. **查询**：跨模块读取走 QueryService 返回 DTO，避免把 ORM 实体泄露到其他模块。
6. **端口边界**：应用层只依赖 `app/ports` 中的抽象（`LlmPort`/`StoragePort`/`AuthPort`）；`agent`、存储、认证适配器在基础设施层实现并注入。领域层不得 import `pydantic_ai`、模型 SDK 或具体适配器。

### 5.2 模块依赖图

```mermaid
flowchart LR
  SH["shared"]
  PORT["app/ports<br/>LlmPort / StoragePort / AuthPort"]
  ID["identity"]
  PL["planning"]
  PR["property"]
  AR["archive"]
  VW["viewing"]
  CM["communication"]
  EX["extraction"]
  VE["verification"]
  IS["issue"]
  CO["comparison"]
  AG["agent<br/>LlmPort 适配器 + AgentJob"]
  AD["admin"]

  PL --> ID
  PR --> PL
  AR --> PR
  VW --> PR
  CM --> PR
  EX --> AR
  EX --> VW
  EX --> CM
  EX --> IS
  EX --> PORT
  VE --> PR
  VE --> AR
  VE --> EX
  VE --> PORT
  CO --> PR
  CO --> PL
  CO --> AR
  CO --> IS
  IS --> PR
  AD --> ID
  AD --> PL
  AD --> PR
  AD --> AR
  AD --> AG
  AG -. 实现 .-> PORT
  SH -. 工具 .- ID
  SH -. 工具 .- AR
  SH -. 工具 .- EX
```

箭头**从依赖方指向被依赖方**（如 `AR --> PR` 表示 archive 依赖 property 做归属校验）；实线＝依赖/调用，虚线＝实现/共享工具；不表示部署单元。`PORT` 是应用层定义的抽象；`agent` 模块实现 `LlmPort` 适配器，业务模块不直接依赖 `agent` 或 Pydantic AI。所有模块在同一进程内。

### 5.3 典型交互

- **上传材料**：API→`archive` 保存材料→应用服务创建 `AgentJob`→返回 202；Worker 执行后，`archive` 创建待确认信息项。
- **确认候选**：API→`archive.confirm_item`→领域状态机校验→写基线/历史→返回新状态。
- **沟通入档**：API→`extraction.dispose(claim, archive)`→`archive` 创建/关联信息项＋断言→条目回写 `resulting_*`。
- **合同核对**：API→`verification.create_task`→读取 `archive` 有效信息与 `extraction` 已审核条目→逐项保存 `VerificationItem`。
- **比较**：API→`comparison.generate`→读取需求快照、档案有效信息、未处理问题→保存不可变结果。

---

## 6. 状态机与工作流组织原则

### 6.1 哪些需要显式状态机

| 流程 | 是否需要 | 状态/事件（要点） | 归属 |
|---|---|---|---|
| 信息项确认/差异/复核 | **需要** | 待确认、已确认、待复核、已排除；差异由未决记录派生；事件：confirm/exclude/restore/source_revised/source_deleted/resolve_recheck(维持/更新/多条件/存疑)/resolve_difference | `archive` 领域服务 |
| 材料处理/提取任务 | **需要（技术态）** | queued、running、succeeded、failed、needs_manual；重试/超时 | `agent`/Worker |
| 提取条目处置 | 需要（轻量） | 待处置→入档/转问题/关联问题/仅保留/忽略 | `extraction` 领域服务 |
| 问题 | 需要（轻量） | 跟踪中→已解决/已关闭未解决 | `issue` 领域服务 |
| 合同逐项处置 | 不需要全局状态机 | 每项独立：待处置/接受/修改/忽略 | `verification` 应用服务 |
| 比较结果 | 不需要状态机 | 不可变快照＋过期标记（由输入版本派生） | `comparison` 应用服务 |
| 看房/沟通记录 | 不需要 | 只有版本/不可覆盖约束 | `viewing`/`communication` |
| Agent 多轮对话 | P0 不需要 | UI 审核取代；若后续需要，用 AgentJob 的 `needs_input` 状态，不引入图编排 | `agent` |

### 6.2 信息项状态机（示意）

```mermaid
stateDiagram-v2
  state "待确认" as P
  state "已确认" as C
  state "待复核" as R
  state "已排除" as E
  [*] --> P
  P --> C: 用户确认
  P --> E: 用户排除
  C --> R: 来源实质修改
  R --> C: 维持原值/采用新值/多条件
  R --> C: 存疑(并开启差异)
  C --> E: 用户排除
  E --> C: 恢复(有基线)
  E --> P: 恢复(无基线)
  C --> C: 新来源冲突(差异待处理)
```

差异不计入确认状态：`差异待处理` 是独立标志，`已排除` 时休眠、恢复后激活。状态转换函数必须校验 I1–I8；每次转换写 `InformationHistory`；禁止在 API/Agent 中直接改状态字段。

### 6.3 实现方式

- **不用通用状态机框架**：状态少、规则明确；用显式转换函数＋守卫＋单元测试即可。表驱动映射可选，但不要引入重量级库。
- **副作用外置**：领域服务只做判定并返回“决策/事件”；写库、发通知、调用 Agent 由应用服务在事务内完成。
- **失败/重试**：AgentJob 用幂等键＋退避重试；超过次数转 `needs_manual`；业务状态转换只由用户操作触发，天然可重入（守卫拒绝非法转换）。
- **中断/恢复**：用户离开页面不应丢任务；任务状态在 DB，页面轮询/刷新可恢复；LLM 调用超时不影响已保存业务数据。

### 6.4 三种“状态”严格分离

| 状态 | 存放 | 权威性 | 生命周期 | 可否被 Agent 改 |
|---|---|---|---|---|
| 业务状态（信息项四态、差异、条目处置、问题三态） | PostgreSQL 业务表 | **唯一事实源** | 长期；有历史 | 否 |
| Agent 执行状态（AgentJob） | PostgreSQL `agent_job` | 仅任务进度 | 短期/可清理 | Worker 可改 |
| LLM 对话上下文 | 进程内存/单次请求 | 非权威 | 单次调用 | 不落业务库 |

**禁止**：把 LangGraph checkpoint（若未来引入）或 AgentJob 输出当作业务数据唯一存储；业务表必须独立完整。

### 6.5 PostgreSQL 任务队列可靠性设计

P0 不引入 Redis/Celery；用 `agent_job` 表＋独立 Worker 轮询。以下为必须实现的行为约束；表/字段细节留待数据库设计阶段。

#### 6.5.1 任务状态

| 状态 | 含义 | 进入条件 | 终态 |
|---|---|---|---|
| `queued` | 可领取 | 创建；重试等待到期；人工重新入队 | 否 |
| `running` | 已被 Worker 领取 | 原子领取成功；写 `worker_id`、`lease_expires_at`、`attempt` | 否 |
| `succeeded` | 成功且结果已落库 | 业务写入与状态更新同事务提交 | 是 |
| `failed` | 技术失败 | 达最大尝试次数或不可重试错误 | 是（可人工重置） |
| `needs_manual` | 需人工处理 | 模型/解析失败且不宜自动重试 | 是（用户可重新入队） |
| `cancelled` | 取消 | 目标材料被删除等系统原因；P0 不提供用户手动取消入口 | 是 |

`needs_manual` 与 `failed` 的区别：前者提示用户手动录入/检查，后者是技术失败；两者都不自动重试，需显式重新入队。

#### 6.5.2 状态转换（示意）

```mermaid
stateDiagram-v2
  [*] --> queued
  queued --> running: 原子领取
  running --> succeeded: 结果落库
  running --> failed: 达上限/不可重试
  running --> needs_manual: 需人工
  running --> queued: 租约过期/可重试
  queued --> cancelled: 目标删除
  running --> cancelled: 目标删除(写入前)
  failed --> queued: 人工重置
  needs_manual --> queued: 人工重新入队
```

#### 6.5.3 原子领取与租约

Worker 在一个事务中执行“领取或回收”：

```sql
UPDATE agent_job
SET status = 'running',
    worker_id = :worker,
    lease_expires_at = now() + interval '5 minutes',
    attempt = attempt + 1,
    started_at = now()
WHERE id = (
  SELECT id
  FROM agent_job
  WHERE (status = 'queued' AND (next_attempt_at IS NULL OR next_attempt_at <= now()))
     OR (status = 'running' AND lease_expires_at < now() AND attempt < max_attempts)
  ORDER BY created_at
  FOR UPDATE SKIP LOCKED
  LIMIT 1
)
RETURNING *;
```

- `FOR UPDATE SKIP LOCKED` 保证同一行不会被两个 Worker 同时领取。
- 领取即写 `worker_id` 与 `lease_expires_at`；任务超过 2 分钟时每 60 秒续租：`UPDATE agent_job SET lease_expires_at = now() + interval '5 minutes' WHERE id = :id AND worker_id = :worker`。
- 租约 5 分钟；单次 LLM/解析超时上限应小于租约（如 120 秒），避免正常任务被误回收。

#### 6.5.4 超时回收

- 领取查询已包含“`running` 且租约过期”的行；其他 Worker 可直接回收。
- 回收前若 `attempt >= max_attempts`，置 `failed`（`last_error='lease expired'`），不再执行。
- 提供 `reap_expired()` 小函数，Worker 每轮领取前调用；P0 不用额外调度器。
- Worker 崩溃：租约到期后自动被接管，无需人工。
- **双写防护**：业务写入前再次校验 `worker_id` 与 `lease_expires_at`；若已被回收，旧 Worker 放弃写入。数据库层可用 `UPDATE ... WHERE worker_id=:worker AND status='running'` 的受影响行数判断。

#### 6.5.5 重试策略

- 最大**总执行次数** 3 次（含首次）；`attempt`＝已开始的执行次数（1..3）；重试退避 30s（第 1 次失败后）、60s（第 2 次失败后）；第 3 次执行失败即终止。120s 仅当 `max_attempts >= 4` 时使用，P0 不使用。
- 可重试：网络超时、429、5xx、空响应/截断、Schema 修复后仍失败（有限次）。
- 不可重试：401/403、模型或配置错误、目标材料不存在、文件格式不支持、输入超长且无法截断。
- 重试不重置 `attempt`；`last_error` 保留最近一次；日志记录 `job_id`、`attempt`、错误类别。
- 达上限：`failed`；若属“可人工修复”（如材料无法解析），置 `needs_manual`。

#### 6.5.6 幂等性（三键分工：建任务／写入／内容去重）

- **建任务幂等（`enqueue_key`）**：`agent_jobs.enqueue_key` 唯一（`UNIQUE(user_id, enqueue_key)`）。自动触发：`hash(task_type, target_type, target_id)`（材料/沟通版本/核对结果本身唯一）；手动触发：客户端 `Idempotency-Key`，同一逻辑请求的网络重试**复用同一 key**，用户再次点击生成新 key。同 key 重复提交返回既有 job，不重复建任务。自动触发每目标/版本仅一次（DEC-1）；P0 无自动多轮提取需求，不引入轮次表。
- **结果写入幂等（`dedupe_key`）**：候选/断言写入统一 `INSERT … ON CONFLICT (dedupe_key) DO NOTHING`。`dedupe_key = hash(property_id, item_code, source_type, carrier_ref, normalized_content, locator)` 为**来源证据键**（不含 job_id）：同一 job 重试命中自己上一轮写入；跨 job 相同内容命中既有断言/条目并复用，不重复创建。
- **ExtractedClaim 每轮独立保留（方案 A）**：主动重新提取创建新 job 与新一轮条目；条目不做跨轮唯一，`disposition` 由用户重新处置；既有 SourceAssertion 经 `dedupe_key` 复用，不重复创建断言。已忽略条目保持忽略，新轮条目可再次处置。
- `origin_claim_ref` 的唯一性在数据库阶段落实（`UNIQUE(origin_claim_id)`）。
- 必测场景：同一请求重复提交、同一 job 执行两次、两个 Worker 同时执行、写入成功后状态更新失败、主动重新提取。

#### 6.5.7 结果与状态一致性

- 应用服务在同一数据库事务内完成：写候选/断言/历史＋`agent_job.status='succeeded'`＋`finished_at`/`result_summary`。
- 业务写入失败：事务回滚，任务保持 `running`；租约到期后重试；幂等键防重复。
- **不在事务内调用 LLM**：LLM 调用在事务外完成，结果落库时再开事务。
- `result_json` 只存任务产物，不作为业务事实源；业务表才是权威。
- 若 LLM 成功但事务提交失败，重试可重新调用模型；P0 允许，但业务写入必须幂等。

#### 6.5.8 终态与清理

- `succeeded`/`failed`/`cancelled` 为终态；`needs_manual` 为“自动流程终态、可人工重新入队”。
- P0 不提供用户手动取消按钮；`cancelled` 仅用于目标被删除等系统原因；运行中任务写入前检查目标是否存在，不存在则丢弃结果并置 `cancelled`。
- **`agent_jobs` 为统一后台任务表**：承载 Agent 任务与维护任务（如 `cleanup_material_file` 材料文件清理，`target_type='material'`）；任务类型 CHECK 区分。
- **目标存在性检查按任务类型分支**：提取类任务要求目标活跃，目标不存在则 `cancelled`；`cleanup_material_file` 要求目标**已墓碑**（`deleted_at IS NOT NULL`），此时正常执行清理；若目标意外活跃则取消。材料删除事务先入队清理任务（`payload` 固化 `storage_key`），再清空材料内容字段（见阶段四 §3.4.1）。
- 任务表按时间清理（如保留 30 天），不影响业务表；需要审计时保留摘要。

#### 6.5.9 最小验证清单

- 两个 Worker 并发领取 100 个任务：每个恰好执行一次。
- 杀死 running 任务的 Worker：租约到期后另一 Worker 接管。
- 同一 job 手动重放：业务表无重复候选/断言。
- 业务写入成功但状态更新失败（模拟）：重试后不重复，最终状态正确。

---

## 7. Agent 与业务逻辑边界

### 7.1 任务划分

| Agent 任务 | 输入（只读快照） | 输出（结构化） | 落库方式 | 用户确认 |
|---|---|---|---|---|
| `extract_material` | 材料文本、房源上下文、信息项目录、已有值摘要 | 候选信息项＋摘录＋定位＋置信度/不确定性 | 应用服务经 `archive` 创建待确认信息项＋断言 | 必须 |
| `organize_observation` | 观察文本、房源档案摘要 | 候选条目（信息/承诺/待确认）＋摘录 | 应用服务经 `extraction` 创建 ExtractedClaim | 必须 |
| `extract_commitments` | 沟通版本文本、房源上下文 | 候选承诺/条件/待确认＋摘录 | 应用服务经 `extraction` 创建 ExtractedClaim | 必须 |
| `extract_contract_items` | 合同文本、固定十项 | 十项摘录＋是否检索到＋定位 | 应用服务经 `verification` 创建 VerificationItem | 必须 |
| `summarize_comparison` | 已生成的比较表（不含原始材料） | 摘要文本＋引用格 | 应用服务保存摘要；失败不阻塞表格 | 仅展示 |
| `suggest_issues`（P1） | 档案/看房/核对摘要 | 建议列表 | 不自动建问题 | 必须 |

### 7.2 协作方式

```mermaid
sequenceDiagram
  actor U as 用户
  participant UI as 前端
  participant API as FastAPI
  participant APP as 应用服务
  participant W as Worker
  participant G as AgentGateway
  participant L as 大模型 API
  participant DB as PostgreSQL

  U->>UI: 上传材料/发起提取
  UI->>API: POST /materials/{id}/extract
  API->>APP: 创建提取任务
  APP->>DB: 保存材料 + AgentJob(queued)
  APP-->>UI: 202 + job_id
  W->>DB: 领取任务(SKIP LOCKED)
  W->>APP: execute_job(job_id)
  APP->>G: LlmPort.extract_material(只读上下文)
  G->>L: 版本化提示词 + JSON Schema
  L-->>G: 候选 JSON
  G->>G: Pydantic 校验/一次修复重试
  G-->>APP: 候选 DTO + 证据
  APP->>DB: 候选 + 断言 + 历史 + job=succeeded（同一事务）
  UI->>API: 查询候选
  U->>UI: 确认/修改/排除
  UI->>API: 提交处置
  API->>APP: 领域状态机校验
  APP->>DB: 确认状态/基线/历史
```

### 7.3 硬性规则

- `LlmPort` 由应用层定义，`agent` 模块的适配器实现；领域层不得 import `pydantic_ai` 或模型 SDK。应用服务只依赖 `LlmPort` 抽象。
- Agent 不持有 DB Session、不 import 仓储、不调用 `archive` 的写接口；只接收 `AgentContext` DTO，返回 `AgentResult` DTO。
- Worker 只负责调度与租约，不直接写业务表；业务写入一律调用应用服务。
- 每个候选必须带：目标事项（或新建建议）、内容、原文摘录/定位、来源类型与载体、置信度、不确定性说明。缺证据的输出不得落库为候选。
- 输出用 Pydantic 模型校验；失败一次修复重试，仍失败则 `AgentJob=failed`，保留原件并提示手动录入。
- 提示词版本化（`prompt_version`），AgentJob 记录模型、版本、耗时、token、错误；便于复现与审计。
- Agent 不得确认、覆盖、排除、关闭问题、生成评分/排名、给法律结论；这些由领域服务与用户操作保证。
- 隐私：只发送必要文本；日志不记录完整原文；演示数据虚构；模型供应商不用于训练（按合同/配置）。

### 7.4 输出校验与证据边界（五层，不可合并）

Pydantic AI 的 `output_type`/Pydantic 校验只保证**结构与类型**，不保证事实正确。候选进入正式记录前必须依次通过：

| 层 | 校验内容 | 失败处理 |
|---|---|---|
| **L1 结构校验** | Schema、必填字段、枚举、类型、长度/数量上限 | 修复重试一次；仍失败→`failed`/`needs_manual` |
| **L2 来源证据校验** | `excerpt` 能在来源文本中定位（规范化空白/字符区间/页/段落）；`source_type` 与载体合法；`found=false` 时允许无摘录（N3） | 该候选拒绝导入，计入 `rejected_count`；UI 提示“证据不足，请手动检查” |
| **L3 业务规则校验** | 信息项类别/性质合法；目标房源属于当前计划；来源类型允许；合同项在固定十项内；条目处置合法；重复项按 `dedupe_key` 合并 | 拒绝该候选并记录原因；不写入正式信息项/条目 |
| **L4 用户确认** | 候选以待确认信息项/待处置条目呈现；置信度仅展示 | 未确认不得进入有效档案；Agent 不得代确认 |
| **L5 正式写入** | 应用服务调用领域状态机，事务内写业务表＋历史＋审计 | 任何一层失败都不得落正式记录 |

**证据校验规则**：

- 材料：摘录在材料文本中规范化后必须可匹配；PDF 记录页码/字符区间，Word/文本记录段落或字符区间。
- 沟通：摘录必须属于所指 `CommunicationVersion`，不能只在最新版本中匹配。
- 观察：摘录必须属于该 `ViewingObservation`。
- 合同：`found=true` 必须有摘录；`found=false` 是合法结果（N3），不因缺摘录被拒。
- 无法定位、来源不明、结构不合规的候选，不进入正式业务记录；任务结果保留拒绝原因，供用户手动补录。
- **置信度只作排序/提示**：不得用阈值自动确认、自动入档或自动关闭差异；低置信度候选可保留但标注“低置信度”，由用户决定。
- 一次任务中部分候选有效、部分被拒：有效候选正常落库，任务可 `succeeded` 并记录 `rejected_count`；全部被拒则 `needs_manual`。UI 必须显示被拒数量与原因。

---

## 8. 框架与技术栈选型

### 8.1 框架比较

> 以下比较是选型决策的记录，不作为本轮重新讨论的入口；结论已在 §10.2 固定（不引入 LangGraph / Microsoft Agent Framework，采用 Pydantic AI）。

| 维度 | LangGraph | Pydantic AI | Microsoft Agent Framework | 纯 SDK + Pydantic |
|---|---|---|---|---|
| 定位 | 低层图编排/持久化执行 | 类型化 Agent 框架 | Agent＋工作流统一框架 | 最小依赖 |
| 结构化输出 | 需自建 | **内建 output_type＋校验/重试** | 支持 | 手写 Schema＋校验 |
| 工具调用 | 支持 | 支持 | 支持 | 手写 |
| 人工介入 | interrupt/checkpoint | 可在应用层做 | workflow/HITL | 应用层做 |
| 状态管理 | checkpoint（执行态） | 运行态 | session/workflow state | 自管 AgentJob |
| 学习成本 | 中高（图/状态/checkpoint） | 低中 | 高（agents/workflows/harness） | 低 |
| 与 FastAPI 协作 | 需自建任务层 | 直接调用 | 需适配 | 直接 |
| 对 3–4 周项目 | 过重 | **合适** | 过重 | 合适（备选） |
| 版本/成熟度（2026-11 核查） | 1.2.x；能力稳定 | v2.x；v2.0 于 2026-06 发布 | 1.x；1.0 于 2026-04 发布，PyPI 1.2.0 | 稳定 |

**LangGraph 判断**：RentMate 的 Agent 流程是“短、线性、以 UI 审核为终点”（提取→校验→落候选→用户处置），没有多步工具循环、没有图内条件分支、没有长时间挂起。LangGraph 的 checkpoint 会与业务表形成第二套状态；引入后要学图、状态、checkpoint、部署，收益低。**不作为首选**；若未来出现多步工具调用/图内人工审批，再评估。
**Pydantic AI 判断**：结构化输出、校验/重试、依赖注入、模型可替换，正好覆盖“多来源材料抽取”的核心需求；它不是 Web 框架，需与 FastAPI 组合。v2 较新，需锁版本、读迁移指南。**推荐作为 Agent 层**。
**Microsoft Agent Framework 判断**：能力全（agents、harness、workflows、state、HITL），但面向多 Agent/企业托管；概念多、版本仍在快速演进，3 人/3–4 周学习成本高。**不推荐**。
**纯 SDK + Pydantic**：最轻，适合团队不想引入 Agent 框架时；功能上完全可行，只是少了内置重试/DI。作为备选。

### 8.2 组合比较

| 组合 | 业务流程 | 状态/HITL | 可维护性 | 类型安全 | 学习成本 | 周期 | 结论 |
|---|---|---|---|---|---|---|---|
| FastAPI＋普通服务＋LangGraph | 可 | 强（图内） | 中 | 中 | 高 | 紧 | 不首选 |
| **FastAPI＋Pydantic AI** | 可 | 应用层 HITL | **高** | **强** | 中低 | 可行 | **主推荐** |
| FastAPI＋LangGraph＋Pydantic AI | 可 | 强 | 低（两框架重叠） | 强 | 高 | 很紧 | 不推荐 |
| MS Agent Framework 统一 | 可 | 强 | 中 | 中 | 很高 | 不可行 | 不推荐 |
| FastAPI＋纯 SDK＋Pydantic | 可 | 应用层 HITL | 高 | 强 | 低 | 最稳 | 备选 |

### 8.3 推荐技术栈

| 层 | 选型 | 理由 |
|---|---|---|
| 前端 | Vue 3＋TypeScript＋Vite＋Pinia＋Vue Router＋Element Plus | 表格/表单密集（比较矩阵、十项核对）；中文生态；学习曲线低 |
| 后端 | Python 3.12＋FastAPI＋Pydantic v2＋Uvicorn | 类型化、OpenAPI 自动生成、异步友好 |
| 数据访问 | SQLAlchemy 2.0＋Alembic | 成熟；迁移可控；团队易上手 |
| 数据库 | PostgreSQL 16/17/18（18 为候选） | JSONB、`SKIP LOCKED` 任务队列、事务/约束完整；18 需验证驱动/云厂商 |
| Agent | **Pydantic AI v2**（锁定小版本）＋OpenAI 兼容 API | 结构化输出/校验/重试/DI；模型可替换 |
| 任务 | PostgreSQL `agent_job` 表＋独立 Worker 进程；`FOR UPDATE SKIP LOCKED` | 不引入 Redis/Celery；运维简单；可重试 |
| 文件 | 本地卷＋鉴权下载接口；`StoragePort` 预留 S3 | P0 简单；隐私可控；后续可换对象存储 |
| 认证 | Argon2 密码哈希＋**单会话令牌**（服务端会话表＋HttpOnly Cookie，SameSite=Lax）；2026-11-26 起不再采用 JWT 双令牌（A2），详见 §9.4 | 同源部署；避免 localStorage XSS；可与 `user_sessions` 表直接复用 |
| 部署 | Docker Compose＋Caddy 单机；**Alpha 不启用 TLS，仅局域网 HTTP**（2026-11-26 确认） | 3 人易运维；公网 HTTPS 转后续版本 |
| 测试 | pytest＋pytest-asyncio＋httpx AsyncClient；状态机单测；Agent Schema 契约测试 | 规则可验证；Agent 输出可回归 |

**版本范围原则**：架构文档不锁死小版本；在 `pyproject.toml` 锁定经验证的组合。Python 3.12；FastAPI 当前稳定 minor；Pydantic 2.x；SQLAlchemy 2.0.x；Alembic 1.x；Pydantic AI 2.x；PostgreSQL 16/17/18 三选一（默认 16/17，18 验证后可选）；数据库驱动优先 psycopg 3.x。升级前先跑迁移与契约测试。

**不引入**：Redis、Celery、Kafka、Kubernetes、GraphQL、微服务框架、通用状态机库、向量数据库（P0 无 RAG）。

### 8.4 技术核查记录（2026-11-19）

| 技术 | 官方依据 | 核查要点 | 本项目用法 |
|---|---|---|---|
| LangGraph | https://docs.langchain.com/oss/python/langgraph/overview | 图/共享状态/节点边；checkpoint 恢复；interrupt 人工介入；durable execution；1.2.x（PyPI/参考站点检索，具体以 PyPI 为准） | 不作为核心；保留未来评估 |
| Pydantic AI | https://pydantic.dev/docs/ai/ | 类型化 output_type；JSON Schema；校验失败重试；工具；依赖注入；多模型供应商；v2.x（v2.0 于 2026-06 发布，具体以 PyPI 为准） | Agent 层结构化输出 |
| Microsoft Agent Framework | https://learn.microsoft.com/agent-framework/overview/agent-framework-overview （页面更新 2026-10-28） | Agents、Harness、Workflows、session state、HITL；Python 支持；1.x（1.0 于 2026-04 发布；PyPI 1.2.0） | 不采用；仅作对比 |
| FastAPI / SQLAlchemy / Pydantic | 各自官方文档 | 稳定；FastAPI 生成 OpenAPI；SQLAlchemy 2.0；Pydantic 2.x | 主栈 |
| PostgreSQL 16/17 | https://www.postgresql.org/docs/ | 成熟稳定；驱动与云厂商支持充分；JSONB/SKIP LOCKED 可用 | 默认优先 |
| PostgreSQL 18 | https://www.postgresql.org/docs/18/ | 当前稳定大版本候选；JSONB/SKIP LOCKED 可用；需验证 psycopg/SQLAlchemy/云厂商 | 候选；与 16/17 择优 |

> 版本号来自 2026-11-19 的官方文档与包索引检索；实施时以 `pyproject.toml` 锁定版本，并在 CI 中固定。PostgreSQL 18 是否采用由部署环境、驱动与云厂商支持决定，不在架构阶段强行锁定。

### 8.5 前端与移动端适配约束

手机是看房、材料上传、信息确认的高频入口；保留 Vue 3＋Element Plus，不更换框架，但必须满足：

- **断点**：≤768px 手机（单列）；769–1200px 平板/小屏（两列）；>1200px 桌面（多列/表格）。以 375px 宽度为最低验收宽度。
- **手机优先页面**：看房记录（拍照/上传、快速文字观察、清单勾选）、材料查看/上传、候选确认、问题处理、房源列表/详情、比较摘要。桌面优先：比较矩阵编辑、十项核对全表、运营后台。
- **比较矩阵**：不得把桌面宽表直接缩小。手机端采用“按房源卡片＋维度分组”或“首列冻结＋横向滚动”；提供“只看已选维度”过滤；单元格可展开查看来源/差异徽标。
- **表单**：单列、触摸目标≥44px、标签在上方；日期/数字使用原生控件；上传支持相机/相册；提交按钮固定在底部安全区。
- **弹窗/抽屉**：手机端全屏 drawer/dialog；避免 hover-only 操作；长按/滑动作为增强，不作为唯一入口。
- **表格**：小屏改为卡片列表；必须保留的表格用横向滚动＋首列固定，字号≥14px。
- **性能**：图片缩略图/懒加载；长列表分页或虚拟滚动按需；避免首屏加载大表格。
- **范围**：P0 为响应式 Web；小程序/原生 App 不在 P0；离线能力不在 P0。
- 本节是架构约束；具体页面布局、组件与视觉在原型/UI 阶段细化。

### 8.6 模型 API 兼容性验证（开发前必做）

“OpenAI 兼容”不等于所有能力可用。正式开发前，用团队实际服务商/模型/Key 做小规模验证，至少覆盖：

| 验证项 | 方法 | 通过标准 |
|---|---|---|
| 结构化输出 | 用 3–5 个真实 Pydantic 模型（候选、承诺、十项）调用；检查 JSON/Schema | 90% 以上一次通过；失败可修复 |
| Tool Calling | 若流程需要工具（P0 提取流程通常不需要）；验证 tools/function call | 能正确返回 tool_calls；不需要则不验收 |
| 超时/异常 | 模拟 429、5xx、超时、空响应、截断 | 有明确错误码/可重试分类；不悬挂 |
| 格式不符 | 返回非 JSON、缺字段、枚举越界 | 校验能拒绝；一次修复重试；仍失败转人工 |
| 长文本/中文 | 使用真实长度的材料/合同片段 | 不截断关键信息；摘录可定位 |
| Pydantic AI 兼容 | 用实际 base_url/model 走 Pydantic AI provider | 能完成一次完整提取；否则记录兼容性风险并提交项目组决定（不擅自替换基线） |
| 成本/延迟 | 记录 token、耗时 | 单任务在可接受范围（如 <60s）；有超时上限 |

验证结果写入 `docs/agent-api-compat.md`（或阶段 3 文档），并据此锁定模型与版本；未通过的能力不得假设可用。

---

## 9. 部署架构

### 9.1 单机 Docker Compose

```mermaid
flowchart TB
  subgraph NET["访问端（Alpha：校园网局域网）"]
    U["浏览器 / 手机"]
  end
  subgraph VM["单台机器（本地/局域网，Docker Compose）"]
    CAD["Caddy :80<br/>静态托管 + 反代（无 TLS）"]
    WEB["Vue 静态资源"]
    API["api 容器 :8000"]
    WRK["worker 容器"]
    DB[("postgres 容器<br/>volume: pgdata")]
    UP[("uploads volume")]
  end
  LLM["大模型 API"]
  U -->|HTTPS| CAD
  CAD --> WEB
  CAD -->|/api| API
  API --> DB
  WRK --> DB
  API --> UP
  WRK --> UP
  API -->|HTTPS| LLM
  WRK -->|HTTPS| LLM
```

### 9.2 运行与运维

- **服务器**：2C4G 起（建议 4C8G）；Ubuntu 24.04；Docker Engine＋Compose。
- **数据库**：PostgreSQL 16/17/18（按兼容性定）容器＋`pgdata` 卷；每日 `pg_dump` 到本机/对象存储，保留 7 天；恢复演练一次。
- **文件**：`uploads` 卷，权限 700；下载走 API 鉴权，不经 Caddy 直接暴露目录。
- **访问方式（2026-11-26 已确认）**：Alpha 采用本地 Docker Compose＋校园网局域网访问，**不配置域名、不做 ICP 备案、不启用 TLS**；`Caddy` 仅作静态托管与 `/api` 反代。公网部署、域名与 HTTPS 转后续版本。
- **环境变量**：`.env`（600 权限）或云密钥管理；`DATABASE_URL`、`LLM_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL`、`UPLOAD_DIR`、`MAX_UPLOAD_MB`、`APP_ENV`（**`JWT_SECRET` 随 A2 取消**；会话有效期阈值参数待确认后补入）。禁止提交仓库。
- **日志**：应用 JSON 日志（request_id、user_id、agent_job_id、latency）；Docker `json-file` 轮转；敏感字段脱敏；可选 Sentry。
- **健康检查**：`/healthz`（DB/存储）；Compose `healthcheck`；部署顺序：迁移→api→worker。
- **CI**：GitHub Actions：`ruff`＋`pytest`＋前端 `build`＋镜像构建；部署用 SSH 拉取/重启，不搞复杂流水线。
- **环境**：local（Compose，热重载）＋prod（同 Compose，独立 DB/卷）；staging 可选，不强制。
- **备份**：DB 每日；uploads 每周；恢复脚本纳入仓库 `ops/`。

### 9.3 团队协作与开发顺序

| 周 | 目标 | 产出 |
|---|---|---|
| W1 | T0：仓库、Compose、迁移、认证、计划/房源/材料壳、演示种子 | 可登录、可建计划/房源、**局域网内可访问** |
| W2 | 链路 A：材料→提取→候选→确认→档案；看房记录 | 证据链可演示 |
| W3 | 链路 B：沟通→承诺→十项核对；比较 | 两条链路闭环 |
| W4 | 问题/审计/演示数据/回归/部署加固/文档 | 可验收版本 |

- 模块 owner 制；跨模块接口先定 DTO/OpenAPI；每周一次集成；迁移文件按模块前缀命名，避免并行冲突。
- 前端用 OpenAPI 生成类型（或手写 DTO 对照），减少前后端猜测。

### 9.4 认证、会话与资源级授权

以下为**已确认方案**（A2，2026-11-26）：单会话令牌＋HttpOnly Cookie。资源级授权与过期/撤销要求不变。

- **凭证（A2，2026-11-26 修订）**：采用**单一服务端会话令牌**，不使用 JWT access_token＋refresh_token 双令牌。会话记录持久化在既有 `user_sessions` 表：Cookie 中只放不透明令牌，服务端以 **SHA-256 哈希**存入 `refresh_token_hash` 列（该列在单令牌模型下即"会话令牌哈希"，**不新增字段、不改表结构**）。Cookie 属性保留 `HttpOnly`、`SameSite=Lax`、`Path=/`，`Secure` 按运行环境配置（HTTPS 下必须开启，局域网 HTTP 环境可关闭）。禁止把令牌放 localStorage。
- **会话有效期（待确认）**：`expires_at` 承担绝对有效期、`last_seen_at` 支撑闲置续期、`revoked_at` 支撑注销；**两者的具体阈值（如闲置 N 天 / 绝对 M 天）尚未冻结**，实现时须由项目组确认，见 §10.3。
- **CSRF**：所有 POST/PUT/PATCH/DELETE 校验 `Origin`/`Referer` 白名单＋双提交 CSRF token（`csrf_token` cookie 非 HttpOnly＋`X-CSRF-Token` 头）；`SameSite=Lax` 不能单独作为唯一防护。
- **CORS**：生产同源（Caddy 反代），不开放 `*`；开发环境只允许 `http://localhost:5173` 等白名单；`allow_credentials=true` 时不得使用通配。
- **退出/失效/撤销（A2）**：退出登录置 `revoked_at` 并清 Cookie；改密、禁用账号递增 `session_version`，使该用户既有会话立即失效；不设刷新令牌，因而不存在"刷新令牌轮换"；闲置超时由 `last_seen_at` 判定，绝对到期由 `expires_at` 判定（阈值待确认）。
- **资源级授权**：用户身份只从服务端会话取，**不得**信任请求体/查询参数里的 `user_id`。每次读取或修改计划、房源、材料、沟通、看房、核对、问题、比较，都校验“当前用户→计划→资源”归属链；越权返回 404（避免枚举），不返回 403 细节。
- **IDOR 防护**：仓储查询必须带 `user_id`/`plan_id` 条件；禁止 `get(id)` 后不做归属检查；文件下载同样校验归属，使用不可猜测 ID 或一次性 token。
- **管理后台**：admin 角色独立校验；只能看聚合/任务元数据，不看用户材料内容；审计登录、删除、重置、导出等敏感操作。
- **测试**：至少覆盖跨用户读取/修改/下载、过期令牌、退出后重放、CSRF 缺失、Origin 伪造。

---

## 10. 风险、限制与待决策事项

### 10.1 风险与应对

| 风险 | 影响 | 应对 |
|---|---|---|
| 3–4 周范围过大 | 交付不完整 | 严格 P0；T0 先行；两条链路优先；砍 P1 不砍文档/演示 |
| LLM 输出不稳定 | 提取错误/格式失败 | Pydantic Schema＋一次修复重试＋人工兜底；失败保留原件 |
| PDF/Word 解析差异 | 提取失败 | 只承诺数字版文本；失败提示手动录入；扫描件 OCR 不在 P0 |
| 局域网访问受限 | 验收设备无法访问 | 提前确认端口放行与同网段；D2 完成一次部署复演 |
| 隐私/模型数据 | 用户顾虑 | 最小化上下文；日志脱敏；演示虚构；不训练 |
| 框架版本变化 | 返工 | 锁定版本；Pydantic AI v2 迁移指南；抽象 AgentGateway |
| 状态规则复杂 | 实现偏差 | 状态机单测覆盖 I1–I8；领域层集中；代码评审 |
| 单机故障 | 演示中断 | 每日备份；健康检查；快速重建脚本 |
| 任务队列积压 | 提取慢 | 单 Worker 足够；可加 Worker 副本；任务超时/重试 |
| 任务租约/幂等缺陷 | 重复候选、任务卡死 | 按 §6.5 实现租约、回收、重试与三键幂等，并做并发/重放测试 |
| CSRF / IDOR | 跨用户访问或数据泄露 | §9.4：CSRF token＋Origin 校验＋资源级归属校验＋越权测试 |
| 移动端可用性 | 看房现场难操作 | §8.5：375px 验收、卡片式比较、拍照上传、全屏抽屉 |
| 模型 API 能力不符 | 结构化输出/异常处理不可用 | §8.6 开发前用真实服务商验证；不合格则退回 OpenAI SDK＋Pydantic |
| PostgreSQL 18 兼容性 | 驱动/云厂商不支持 | 默认 16/17；18 验证 psycopg/SQLAlchemy/云厂商后再采用 |

### 10.2 既定基线（不再列为待决策）

模块化单体＋分层＋轻量 DDD；Vue 3＋Element Plus；FastAPI；PostgreSQL＋SQLAlchemy＋Alembic；Pydantic AI＋OpenAI 兼容 API；PostgreSQL 任务表＋独立 Worker；Docker Compose＋Caddy；不引入 LangGraph/Microsoft Agent Framework；Agent 只产出候选、业务服务负责校验与正式写入。以上已确认，本稿不再作为选项讨论。

### 10.3 仍需项目组确认

| # | 事项 | 选项 | 建议 |
|---|---|---|---|
| 1 | 部署区域与域名 | **【已确认 · 2026-11-26】** 本地 Docker Compose＋校园网局域网访问；不采购服务器与域名，不做 ICP 备案与公网 TLS | Alpha 阶段即在局域网内验收；公网部署转入后续版本 |
| 2 | 认证方式 | **【已确认 · A2 · 2026-11-26】** 单会话令牌＋HttpOnly Cookie（复用 `user_sessions`，不再使用 JWT 双令牌） | 按 §9.4 执行；CSRF 与 Origin 校验保留 |
| 3 | 材料替换（B′） | P0 不提供 / P0 提供 | 架构已留扩展点；按项目组决定，不阻塞 |
| 4 | C6 比较映射 | 旧五值重推 / 新双轨映射 | 在 `comparison` 留映射层，按 C6 结论实现 |
| 5 | PostgreSQL 大版本 | 16 / 17 / 18 | 默认 16/17；18 验证驱动/云厂商后可选 |

> 1–2 影响部署与安全实现；3–4 是既有业务待确认；5 是技术兼容性选择，可在阶段 4/6 定。

---

## 附录 A：关键设计取舍摘要

1. **单体而非微服务**：3 人/3–4 周；模块边界用代码纪律而非网络。
2. **模块化而非纯分层**：按业务能力分模块，避免 `services/` 大杂烩；目录按复杂度组织，简单模块不必凑齐四层。
3. **显式状态机而非通用框架**：信息项规则复杂但状态少；显式函数最可测。
4. **Agent 只产出候选**：业务表写入必经应用服务与用户确认；Agent 无 DB 权限。
5. **Pydantic AI 而非 LangGraph**：结构化抽取是核心；图编排/checkpoint 对本项目是额外复杂度。
6. **Postgres 任务队列而非 Redis/Celery**：单库、少组件、足够用；`SKIP LOCKED` 可靠。
7. **单机 Compose 而非 K8s**：局域网演示与课程交付；运维成本最低。
8. **业务状态/任务状态/LLM 上下文三分**：避免把 checkpoint 当业务库。

## 附录 B：与阶段一模型的对应

| 领域对象 | 所属模块 | 持久化（阶段 4 决定） | 备注 |
|---|---|---|---|
| User/RentalPlan/Requirement | identity/planning | 是 | 计划隔离 |
| Property | property | 是 | 四态 |
| Material/MaterialLink | archive | 是 | 计划级；多引用 |
| InformationItem/SourceAssertion/InformationHistory/DifferenceRecord | archive | 是 | 三维状态；来源类型/载体 |
| ExtractedClaim | extraction | 是 | 分诊路径；入档生成断言 |
| Viewing* | viewing | 是 | 观察不可变 |
| CommunicationRecord/Version | communication | 是 | 版本化 |
| VerificationTask/Item | verification | 是 | 十项 |
| Issue/IssueLog | issue | 是 | 三态 |
| ComparisonPlan/Dimension/Result | comparison | 是 | 结果快照 |
| AgentJob | agent | 是（技术表） | 非业务事实源 |

> 本稿只给出模块归属与持久化“是否需要”，不设计表/字段/索引；数据库设计在阶段 4 进行。

## 附录 C：本次修订说明（相对上一版）

| 章节 | 修改 |
|---|---|
| §3.1/§3.2/§4.1/附录 A | 统一“12 个业务模块＋1 个 shared”；目录按复杂度组织，不强制四层 |
| §3.1/§4.2/§5.1/§5.2/§7.2/§7.3 | 明确 `LlmPort` 由应用层定义、`agent` 模块实现适配器；领域层不依赖 Pydantic AI；依赖图与协作图同步 |
| §6.5（新增） | PostgreSQL 任务队列：状态、原子领取、租约、超时回收、重试、幂等、结果事务、终态 |
| §7.4（新增） | 五层校验：结构/证据/业务规则/用户确认/正式写入；Pydantic 校验≠事实正确；置信度不作自动确认 |
| §8.3/§8.4/§10.3 | PostgreSQL 18 纳入候选；版本范围原则；不锁死小版本 |
| §8.5（新增） | 移动端响应式约束：手机优先页面、比较矩阵、表单/上传/弹窗 |
| §8.6（新增） | 模型 API 兼容性验证：结构化输出、Tool Calling、超时/异常、格式不符、Pydantic AI 实际兼容 |
| §9.4（新增） | 认证安全：CSRF、Origin、会话失效/撤销、资源级授权、IDOR 防护 |
| §10.1/§10.2/§10.3 | 风险补充；既定基线单列，不再作为待决策；仅保留部署/认证/B′/C6/PG 版本 |
