# RentMate 技术实现与部署设计说明（阶段六）

**文档性质**：阶段六工程实施方案建议稿，供项目组审查后作为开发执行依据；不修改阶段一至五已验收文档；不包含业务代码与迁移文件（本阶段只设计，不实现）。
**编写日期**：2026-11-22。
**依据**：阶段一领域模型（23 对象、INV-01～20）、阶段二架构（§4 模块、§6.5 任务队列、§7.4 五层、§8.5 双角色）、阶段三流程（S1–S9、DEC-1 方案 B、三键幂等）、阶段四数据库（29 表、复合约束、列级权限）、阶段五接口与页面清单。
**阶段五四项建议已纳入实现规范**：§13（shelve、dispose 幂等、摘要重新生成、核对 Idempotency-Key）。
**未决事项**：B′（材料替换）、C6（比较映射）保持待确认，本稿给出最小暂行处理（§12）；PostgreSQL 大版本为待项目组决策（§12）。开放注册策略已于 2026-11-26 由 D-105 确认；部署方式已于同日确认为本地 Docker Compose＋局域网访问（§9.3），均不再列为未决。

---

## 1. 设计依据与工程约束

| 约束 | 内容 | 实现取向 |
|---|---|---|
| 团队/周期 | 3 人、3–4 周 | 模块化单体；先闭环后完善；不过度工程 |
| 架构基线 | 模块化单体＋分层＋轻量 DDD；FastAPI；PostgreSQL＋SQLAlchemy 2.0＋Alembic；Vue 3＋Element Plus；Pydantic AI；PostgreSQL 任务表＋独立 Worker；Docker Compose＋Caddy | 按基线实现，不引入 Redis/Celery/LangGraph/微服务 |
| 质量底线 | Agent 不绕过用户确认；来源追溯不断裂；幂等/租约/快照不可变；用户数据隔离 | 数据库约束＋应用服务双保险（阶段四已定） |
| 交付 | **局域网访问**（校园网内）＋两份说明书＋原型 Demo＋博客/仓库 | 部署与文档纳入计划；公网部署转后续版本 |

**阶段五四项建议的落点**：全部纳入本稿（shelve→§3.2/§4.3；dispose 幂等→§3.4/§5.4；摘要重新生成→§5.6；核对 Idempotency-Key→§5.7/§4.9）。

---

## 2. 工程总体组织

### 2.1 仓库与运行单元

```text
rentmate/
├── backend/                 # FastAPI 应用 + Worker（同一代码库，两个入口）
│   ├── app/
│   │   ├── main.py          # API 工厂（lifespan：连接池/启动检查）
│   │   ├── worker_main.py   # Worker 入口（独立进程）
│   │   ├── core/            # settings(pydantic-settings)、security、errors、logging、ids
│   │   ├── ports/           # LlmPort / StoragePort / AuthPort 抽象
│   │   ├── db/              # base(DeclarativeBase+naming_convention)、session、types
│   │   ├── modules/
│   │   │   ├── identity/    # api.py service.py repo.py models.py schemas.py
│   │   │   ├── planning/    # 按模块复杂度裁剪子目录（阶段二原则）
│   │   │   ├── property/
│   │   │   ├── archive/     # 最大模块：材料/信息项/断言/历史/差异
│   │   │   ├── viewing/
│   │   │   ├── communication/
│   │   │   ├── extraction/  # ExtractedClaim + EvidenceValidator + ClaimAligner
│   │   │   ├── verification/
│   │   │   ├── issue/
│   │   │   ├── comparison/
│   │   │   ├── agent/       # gateway(LlmPort 实现) jobs repo pipeline prompts/ schemas/
│   │   │   └── admin/
│   │   └── shared/          # 错误码、分页、时钟、幂等键工具（无业务规则）
│   ├── alembic/             # 0001_initial 起步，模块前缀命名
│   ├── scripts/             # seed_demo.py / create_user.py / reset_demo.py（migrator 连接）
│   ├── tests/               # 分层测试（§6）
│   └── pyproject.toml       # uv/pip + 锁定版本
├── frontend/                # Vue 3 + TS + Vite（§4）
├── ops/                     # docker-compose.yml、Caddyfile、备份/恢复脚本
└── docs/                    # 阶段成果汇编（两份说明书素材）
```

- 两个运行入口：`uvicorn app.main:app`（API）与 `python -m app.worker_main`（Worker）；同一镜像，不同 command。
- 依赖方向强制：`domain` 不 import `pydantic_ai`/`infra`；跨模块只调用 `service/query`；`app/ports` 由 `agent`/存储/认证适配器实现（阶段二 §5.1 规则 6）。

### 2.2 三人分工总览（按模块与交付，详见 §10.3）

| 成员 | 主责 | 兼管 |
|---|---|---|
| A | 后端核心：`shared/db/identity/planning/property/archive`＋`agent`(gateway/jobs/pipeline/worker)＋Alembic | 模型 API 验证、提示词 |
| B | 业务后端：`communication/viewing/extraction/verification/issue/comparison/admin`＋演示种子 | 两份说明书汇编 |
| C | 前端全部＋部署（Compose/Caddy/备份）＋原型（墨刀） | 联调协调、接口 Mock |

---

## 3. 后端工程实现

### 3.1 分层职责（每模块按需裁剪）

| 层 | 文件 | 职责 | 禁止 |
|---|---|---|---|
| api | `api.py` | 路由、请求 Schema 校验、依赖注入（当前用户/归属）、调用 service、错误映射 | 业务规则、SQL |
| application | `service.py` | 用例编排、事务边界、跨模块调用、事件副作用 | 直接 ORM 跨模块 |
| domain | `domain.py`/`rules.py` | 实体行为、状态机转换函数、不变量校验、资格派生 | SQL/HTTP |
| infra | `repo.py`、`models.py` | SQLAlchemy 模型、仓储、StoragePort/AuthPort 适配 | 业务判定 |
| schemas | `schemas.py` | Pydantic 请求/响应模型 | — |

> **分层裁剪规则（A1，2026-11-26）**：按模块复杂度决定是否启用 `domain.py`，**不强制所有模块四层齐全**，但不改变分层职责、模块边界与依赖方向。
> - **简单模块**（`identity`、`planning`、`property`、`viewing`、`communication`、`issue`、`verification`、`comparison`、`admin`）：采用 `api.py + service.py + repo.py + schemas.py`，状态与规则写在 `service.py`。
> - **复杂模块**（`archive`、`extraction`、`agent`）：保留 `domain.py`，承载状态机（I1–I8）、不变量、资格派生与差异裁决。
> - 依赖方向仍为 `api → service → repo`；禁止跨模块 import 对方 `repo`/ORM；`domain` 不得 import `pydantic_ai` 或具体适配器。
> - 若某模块在开发中规则复杂度上升（如需引入状态机），**允许补建 `domain.py`**，但不得因此改变模块对外接口。

### 3.2 关键实现约定

- **Pydantic 双模型**：`schemas.py`（API 请求/响应）与领域实体分离；转换在 service 层完成；ORM 模型不外泄（阶段二“ORM 不跨模块”）。
- **事务**：FastAPI 依赖注入请求级 `Session`；service 方法不自行 commit，事务由路由/事务所有者负责。关键写路由在构造 2xx 响应前调用 `commit_or_compensate`，提交失败回滚并执行存储补偿；只读接口可沿用依赖退出时提交；M10 `generate` 使用独立 `REPEATABLE READ` 会话并由路由显式提交。
- **统一异常**：`shared.errors.AppError(code, message, http_status, details)`；`main.py` 全局 handler 映射 §4.1 错误码；未知异常→500＋`request_id`。
- **日志**：structlog/JSON；字段 `request_id/user_id/module/action/latency`；LLM 日志只记 `agent_job_id/token/耗时/错误码`，不落原文。
- **认证（A2，2026-11-26 修订）**：Argon2（`argon2-cffi`）＋**单一服务端会话令牌**写 HttpOnly Cookie（`SameSite=Lax`，`Secure` 按环境开启）＋`csrf_token` 双提交 Cookie＋`Origin` 校验。会话行存 `user_sessions`（`refresh_token_hash` 存会话令牌的 SHA-256），`expires_at`/`revoked_at`/`last_seen_at`/`session_version` 语义不变；`session_version` 递增使该用户全部会话失效。**不使用 JWT，不引入 `pyjwt`，不实现 access/refresh 双令牌与刷新轮换。** `CurrentUser` 依赖注入解析并缓存。
- **资源级授权**：`Ownership.require_plan/require_property(user, id)` 依赖；仓储查询强制 `join plan where user_id=…`；越权一律 404。

### 3.3 会话与幂等头

- `Idempotency-Key` 头由 `deps.idempotency()` 解析：自动触发类端点由服务端生成键；手动触发类要求客户端提供（缺失→422）。
- `enqueue_key` 冲突→返回既有 job（`IDEMPOTENT_REPLAY`，`replayed=true`）。
- `X-CSRF-Token` 与 Cookie 双提交校验中间件（阶段二 §9.4）。

---

## 4. 前端工程实现

### 4.1 目录结构

```text
frontend/src/
├── api/            # client.ts(axios/fetch 封装) + generated/(OpenAPI 类型) + modules/*.ts
├── stores/         # auth.ts(token/csrf/user) context.ts(当前计划/房源) jobs.ts(轮询注册表)
├── router/         # 路由表＋守卫（未登录→/login；admin 路由角色守卫）
├── views/          # auth/ plans/ properties/(materials,archive,viewing,communication,verification,issues) comparison/ tasks/ admin/
├── components/     # 通用：SourceDrawer(来源追溯抽屉) ItemBadge(状态/差异/来源徽标) JobStatus ClaimCard DiffPanel CompareMatrix(桌面)/CompareCards(移动) UploadPanel
├── composables/    # useAuth useJobPolling(job_id→状态) useUpload(相机/相册/校验) useOwnership
└── utils/          # 错误映射、格式化、375px 断点常量
```

### 4.2 关键交互实现

- **任务轮询**：`useJobPolling(jobId)`：2s 起步、×1.5 退避、上限 15s；`succeeded/failed/needs_manual` 时停止并触发回调刷新列表；页面离开自动取消。
- **上传**：`UploadPanel`：Element Plus `el-upload` 自定义请求→`POST /materials`（multipart）；图片 `accept="image/*"` 移动端唤起相机/相册；超限/格式前置校验（413/415 映射友好提示）。
- **防重复提交**：所有写请求按钮 loading 锁定；手动触发类自动生成并携带 `Idempotency-Key`（每次点击新 key，重试复用）；`IDEMPOTENT_REPLAY` 静默跳转已有对象。
- **错误处理**：`api/client.ts` 拦截器→`AppError` 统一 toast/表单错误；`401` 跳登录；`VERSION_CONFLICT` 提示刷新；`OVERREACH/NOT_FOUND` 提示无权或不存在。
- **状态管理**：Pinia 仅放会话与全局上下文；页面数据用组件级 `ref`＋组合式请求，避免全局缓存失效问题。
- **结果过期徽标（A3）**：`stale` 由后端在 `GET /results/{rid}` 时按输入对象的 `updated_at` 与 `result.created_at` 派生并随 ResultDTO 返回；**前端只渲染徽标与提示文案，不在客户端比较时间或推断过期**。
- **Element Plus 规范**：表格仅桌面（>1200px）；`el-drawer` 移动全屏；统一 `size="default"`；主题色/暗色不作为 P0。

### 4.3 移动端优先策略

- 断点：≤768px 单列（最低验收 375px）；769–1200px 两列；>1200px 桌面。
- 移动优先页面：看房记录（拍照/语音备注不入 P0/快速观察）、材料上传/预览、候选确认、问题处理、房源列表。
- 比较矩阵：桌面 `el-table`；≤768px 切换 `CompareCards`（按房源卡片＋维度分组），数据同源（同一 ResultDTO）。
- 十项核对：窄屏改分组列表＋逐项抽屉，不用宽表。

---

## 5. Agent 与 Worker 实现

### 5.1 Pydantic AI 集成

- `agent/gateway.py`：`AgentGateway` 实现 `LlmPort.execute(task_type, context) → AgentResult`；内部按 `task_type` 选择预配置 Agent（`output_type` 为对应 Pydantic 模型：`MaterialCandidates`/`CommitmentClaims`/`ObservationClaims`/`ContractItems`/`ComparisonSummary`）。
- 模型接入：`OpenAIChatModel(base_url=LLM_BASE_URL, api_key=LLM_API_KEY, model=LLM_MODEL)`；Pydantic AI v2 锁定小版本；离线测试用其内置 `TestModel`/`FunctionModel`。
- 失败处理：`ValidationError`→一次修复重试（把校验错误回喂）；仍失败→`AgentResult.failed`；网络/429/5xx→可重试分类。
- 提示词：`agent/prompts/{task_type}.md`＋`prompt_version` 常量；与代码同版本化。
- **P0 不使用工具调用**；阶段二 §8.6 验证清单只覆盖结构化输出/超时/异常/格式不符/中文长文本。

### 5.2 校验分工（五层落点）

| 层 | 执行者 | 实现 |
|---|---|---|
| L1 结构 | Pydantic AI（output_type）＋Gateway | Schema 校验＋一次修复重试 |
| L2 证据 | `extraction.EvidenceValidator` | 摘录规范化匹配（空白归一/字符区间/版本限定） |
| L3 业务 | 所属模块规则钩子 | 目录/类别/归属/去重（`dedupe_key`）/关系核实（数值比较优先） |
| L4 确认 | 前端＋应用服务 | 用户处置端点（§5.4） |
| L5 写入 | 领域状态机＋service | 同事务写正式表＋History |

### 5.3 Job 生命周期实现（对齐阶段二 §6.5/阶段四 §3.10.1）

```text
enqueue(task_type,target,payload,enqueue_key):
  INSERT agent_jobs … ON CONFLICT (user_id,enqueue_key) DO NOTHING RETURNING
  → 冲突时 SELECT 既有行 → 返回 {job, replayed:true}

Worker 主循环（asyncio）:
  1. reap_expired(): running+expired+attempt>=max → failed
  2. claim: UPDATE … FOR UPDATE SKIP LOCKED（queued 到期 / running 过期且 attempt<max）
     → running + worker_id + lease(5min) + attempt+1
  3. 启动续租协程（每 60s，WHERE id/worker_id）
  4. dispatch(task_type): 组装 AgentContext（只读 DTO）→ AgentGateway → L1
     → 模块回调: L2 EvidenceValidator → L3 规则 → 候选持久化（ON CONFLICT (dedupe_key) DO NOTHING）
  5. 同事务: 业务写入 + job.status='succeeded' + finished_at + result_summary
  6. 异常分类: 可重试→queued+backoff(30/60)；不可重试→failed；可人工修复→needs_manual
```

- **状态/业务分离**：job 事务只写候选表（待确认/待处置）；确认/入档走独立同步端点（§5.4）。
- **目标检查分支**：提取类要求目标活跃；`cleanup_material_file` 要求目标已墓碑（阶段二 §6.5.8）。材料删除事务先取 `storage_key`、置墓碑/清列/解链，再用固化的 `{material_id,storage_key}` 入队清理任务（同一事务）；Worker 在真正删除文件前再次只读校验 material 仍为墓碑，失败不删文件并按 cleanup 失败语义记录。

### 5.4 L4 用户确认与 L5 正式写入（独立同步操作）

| 端点 | 触发的领域操作 | 事务 |
|---|---|---|
| `POST /items/{id}/confirm` | 状态机 pending→confirmed；写基线/History | 独立事务 |
| `POST /items/{id}/exclude|restore` | 排除/恢复（回 status_before_exclusion）；差异休眠/激活（查询派生） | 独立事务 |
| `POST /differences/{id}/resolve` | 四出口；split 建兄弟项 | 独立事务 |
| `POST /claims/{id}/dispose` | archive→建/关联 item＋断言（同事务三引用）；issue→Issue+link | 独立事务 |
| `POST /verification-items/{id}/disposition` | 逐项处置；全部非 pending→task.completed_at | 独立事务 |

幂等/并发：重复处置命中终态守卫→409（同 action 幂等返回 200，见 §13）；信息项 `version` 乐观锁；差异未决唯一索引冲突→并入现有记录（S4-A）。

### 5.5 比较摘要异步与核对两步式

- 摘要：`POST /results/{rid}/summarize`→job→`ComparisonSummary` 新记录（追加不覆盖）；失败不阻塞表格；过期结果仍可生成（摘要标注过期语境）。
- 核对两步式：①`POST /materials`（合同，origin=contract）→可预览；②`POST /verifications {material_id}`（Idempotency-Key）→tasks+items×10 同事务+入队。十行均为待处置，无“半完成正式结果”。

### 5.6 Agent vs 应用服务职责清单（实现级）

| AgentGateway/Pydantic AI | 应用服务（Python） |
|---|---|
| 文本理解、候选抽取、承诺/待确认识别、条款定位、摘要撰写、关系建议 | 归属/权限校验、状态机迁移、L2 证据匹配、L3 目录/去重/数值比较、入档事务、差异开合、比较快照生成、任务租约/重试、文件删除 |

---

## 6. 文件存储实现

- **方式**：本地卷 `./data/uploads`（Compose volume `uploads`）；`StoragePort` 两个实现：`LocalStorage`（P0）/`S3Storage`（预留）。
- **路径**：`uploads/{material_id}/{uuid}_{safe_filename}`；`storage_key` 存相对键；下载走 `GET /materials/{mid}/content`（归属校验＋流式返回），不经 Caddy 静态暴露。
- **校验**：扩展名白名单 `.txt/.md/.pdf/.docx/.png/.jpg/.jpeg`；`MAX_UPLOAD_MB`（默认 20）；magic bytes 校验（`%PDF`/`PK`/图片头）；文件名安全化（不落原文件名到磁盘）。
- **删除**：见 §5.3 清理分支——DB 提交后 Worker 按 `payload.storage_key` 删文件；文件缺失=成功；`UNIQUE(storage_key)` 防共享误删。
- **环境**：开发与生产同为 volume 挂载（路径不同）；备份每周（§9.4）。

---

## 7. 数据库实现与初始化

### 7.1 ORM 映射

- 阶段四 29 表 → SQLAlchemy 2.0 `Mapped`/`mapped_column` 模型；`MetaData(naming_convention)` 统一约束名（`uq_/ck_/ix_/fk_`）。
- 每模块 `models.py` 只定义本模块表；跨模块 FK 用字符串表名（`"rental_plans.id"`）避免 import 循环。
- CHECK/部分唯一/复合 FK 全部在模型层声明（`CheckConstraint`、`Index(..., postgresql_where=...)`），与阶段四 §3/§6.2 一一对应。

### 7.2 Alembic 策略

- `0001_initial`：29 表全量（含索引/CHECK/复合 FK）；此后按模块前缀递增。
- autogenerate 仅作草稿：部分索引、`DEFERRABLE`、列级权限需人工补写。
- 部署顺序：`migrator` 角色执行 `alembic upgrade head` → 应用角色授权脚本（§7.3）→ api/worker 启动（healthcheck 依赖迁移完成）。
- 生产禁 `create_all()`；测试环境用迁移建库。

### 7.3 角色与权限实现

```sql
-- 初始化（migrator 执行，ops/init_roles.sql）
CREATE ROLE app LOGIN PASSWORD '…';
GRANT CONNECT ON DATABASE rentmate TO app;
GRANT USAGE ON SCHEMA public TO app;
GRANT SELECT, INSERT ON ALL TABLES IN SCHEMA public TO app;
REVOKE ALL ON alembic_version FROM app;
GRANT UPDATE (stale_at, stale_reason) ON comparison_results TO app;
-- W1/D-5：Agent 回调/处置/档案关联实际写入列（证据快照列仍不可变）
GRANT UPDATE (found, excerpt, locator, archive_item_id, archive_link_status,
              archive_value_snapshot, text_match, disposition, manual_excerpt,
              disposition_note, disposed_by, disposed_at, updated_at)
  ON verification_items TO app;
GRANT UPDATE (source_status, excerpt, superseded_by) ON source_assertions TO app;
GRANT UPDATE (parse_status, parse_error, deleted_at, content_deleted_at, content_text, parsed_text, storage_key, byte_size, mime_type, updated_at) ON materials TO app;
-- W1/D-4：已验收 CMP-04/CMP-06 需要硬删除配置行；其余业务表 app 无 DELETE
GRANT DELETE ON comparison_dimensions, comparison_plan_properties TO app;
-- 其余可变表：GRANT SELECT, INSERT, UPDATE
-- 追加表（history/issue_logs/summaries/versions/observations/audit）：仅 SELECT, INSERT
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT ON TABLES TO app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE ON SEQUENCES TO app;
```

- 追加表加 `BEFORE UPDATE OR DELETE` 守卫触发器（双保险，成本低）。
- 演示重置/审计查询使用 `migrator` 连接（`ops/reset_demo.py`）。
- **注意**：`app` 角色原则上无 DELETE——所有“删除”均为墓碑/软删除/状态化（与阶段四 §5 一致）；唯一例外是 W1/D-4 批准的 `comparison_dimensions`、`comparison_plan_properties`（M10 CMP-04/CMP-06 硬删除配置行）。级联删除/演示重置仍由 migrator 重置脚本触发。

### 7.4 并发/锁/幂等实现注意

- 信息项乐观锁：`UPDATE … WHERE id=? AND version=?`，0 行→409。
- 差异未决唯一：捕获 `unique_violation`→重查并入（S4-A）。
- 任务领取/租约/重试：严格按阶段二 §6.5.3–6.5.7 SQL；`pool_pre_ping`、`statement_timeout`。
- `ON CONFLICT (dedupe_key) DO NOTHING`：注意唯一索引必须是 `UNIQUE(dedupe_key)`（非复合），与补充报告定稿一致。

### 7.5 演示数据与隔离

- `seed_demo.py`（migrator）：演示用户＋`is_demo=true` 计划×2＋房源×3＋材料（含冲突租金）＋看房＋沟通＋承诺条目＋合同＋十项＋问题；覆盖验收场景一至八。
- `reset_demo.py`：按阶段四 §5 依赖顺序删除演示范围后重播种；真实数据（`is_demo=false`）不受影响。
- 隔离：所有查询按 `user_id` 归属链过滤；演示账号独立。

---

## 8. 测试与质量保障

| 层 | 工具 | 覆盖 | P0 |
|---|---|---|---|
| 领域单测 | pytest（纯内存） | 信息项状态机全转换（I1–I8）、差异开合/休眠/激活、ClaimAligner 三级裁决、EvidenceValidator、D-100 资格派生 | ✓ |
| 服务/DB 事务 | pytest＋测试库（迁移建库）＋每用例回滚 | 确认/入档/差异/删除事务；复合 FK 生效；部分唯一冲突并入；乐观锁 409 | ✓ |
| API 测试 | httpx AsyncClient＋Cookie | 认证/CSRF/越权 404/参数校验/错误码/幂等重放 | ✓ |
| Agent 测试 | Pydantic AI TestModel/FunctionModel＋Mock LlmPort | 六类 Schema 契约；L1 失败路径；证据不足拒收；无工具确认 | ✓ |
| Worker 测试 | 测试库＋两 Worker 协程 | 领取互斥、租约过期接管、重试退避、幂等重放、cleanup 分支（墓碑执行/活跃取消） | ✓ |
| 端到端 | 脚本（httpx 顺序调用） | 链路 A/B 全流程（对应验收场景一至六） | ✓（脚本化） |
| 联调/移动端 | 手工＋浏览器 375px | 双端适配、上传、轮询体验 | ✓（手工清单） |
| 部署验证 | smoke 脚本 | /healthz、登录、演示数据存在 | ✓ |

**业务风险专项用例（P0 必须）**：Agent 产候选不入确认状态（查库断言）；确认后才有基线（断言 pending 无基线）；追溯链三跳查询（item→assertion→carrier）；同 `dedupe_key` 重放不重复；材料删除后 link/断言状态与文件清理；`comparison_results.snapshot` UPDATE 被拒；跨用户 404。**时间允许**：Playwright E2E、负载冒烟、快照版本迁移测试。

---

## 9. 部署与运行设计

### 9.1 Compose 服务（ops/docker-compose.yml）

| 服务 | 镜像/构建 | 端口 | 说明 |
|---|---|---|---|
| caddy | caddy:2 | 局域网 80 | **不启用自动 TLS**（A2/部署决策：局域网 HTTP）；静态前端＋`/api` 反代 api |
| api | build backend | 内部 8000 | Uvicorn（2 worker） |
| worker | 同镜像 | — | `python -m app.worker_main`（可 1–2 副本） |
| db | postgres:16-alpine | 内部 5432 | volume `pgdata`；healthcheck |
| backup | alpine+cron | — | 每日 `pg_dump`→`backups/` 卷，保留 7 天 |

volumes：`pgdata`、`uploads`、`caddy_data`。依赖顺序：db(healthy)→migrate→api/worker。

### 9.2 前端静态与 API

- 前端 `npm run build` 产物挂载给 Caddy（`root * /srv/frontend`）；SPA fallback；`/api/*` 反代 api；`/materials/{id}/content` 一律走 API 鉴权，不在 Caddy 暴露 uploads。
- 宿主机：**开发机或校园网内一台机器**（2C4G 起）；Docker Engine＋Compose。服务监听 `0.0.0.0`，同网段设备通过 `http://<主机局域网IP>:80` 访问。

### 9.3 访问方式（**已确认 · 2026-11-26**）

- Alpha 阶段统一采用**本地 Docker Compose＋校园网局域网访问**：不采购云服务器，不购买域名，不做 ICP 备案，不启用公网 TLS。
- 访问地址为 `http://<主机局域网IP>/`（前端静态）与 `http://<主机局域网IP>/api/v1`（接口）；`Caddyfile` 只做静态托管与 `/api` 反代，不配置证书与域名。
- 由此带来的两处实现约束：① `Secure` Cookie 在该环境必须**可配置关闭**，但 CSRF 双提交与 `Origin` 校验**不得关闭**，`Origin` 白名单需包含局域网 IP；② 前端 `VITE_API_BASE` 需可配置为局域网地址，不硬编码 `localhost`。
- 公网部署、域名与 HTTPS 转入后续版本，本阶段不作为验收条件。

### 9.4 环境变量与密钥

`.env`（600 权限，不入库）：`DATABASE_URL(app)`、`DATABASE_URL_MIGRATOR`、`LLM_API_KEY`／`LLM_BASE_URL`／`LLM_MODEL`、`STORAGE_DIR`、`MAX_UPLOAD_MB`、`APP_ENV`、`ALLOW_REGISTER`（D-105 注册开关，默认开启）。**`JWT_SECRET` 随 A2 取消**；会话有效期阈值参数待确认后补入。备份到密码管理器；轮换流程写入 `ops/`。

### 9.5 备份/恢复/日志/健康检查/更新

- 备份：每日 `pg_dump`（cron 容器）＋uploads 每周 tar；恢复演练一次（`ops/restore.md`）。
- 日志：JSON（request_id/user_id/agent_job_id/latency）；`json-file` 轮转（max-size 10m×3）；错误聚合可选 Sentry（P1）。
- 健康检查：`/healthz`（DB/存储探测）；Compose healthcheck＋`depends_on: condition`。
- **更新顺序**：拉镜像→`alembic upgrade head`（migrator）→授权脚本→滚动重启 api→worker→Caddy 不动；失败回滚镜像（迁移向前修复）。

---

## 10. 开发实施规划

### 10.1 依赖分析（必须先行的公共能力）

```text
D0 仓库/Compose/CI/迁移框架/auth/shared 错误
→ D1 property/planning CRUD + 前端骨架登录
→ D2 archive(材料+信息项状态机+断言) ← 依赖 D0/D1
→ D3 agent(jobs 表+Worker+Pydantic AI+extract_material) ← 依赖 D2
→ D4 确认/差异端点 ← 依赖 D2
→ D5 communication/viewing/extraction(claims) ← 依赖 D2/D3
→ D6 comparison ← 依赖 D1/D2
→ D7 verification(两步式) ← 依赖 D2/D5
→ D8 issue ← 依赖 D5
→ D9 admin/演示种子/清理任务/列级权限 ← 依赖 D3
```

并行线：前端自 W1 起以**统一 API Client＋`VITE_USE_MOCK`＋`mock/fixtures`** 并行开发页面（A4，不使用 MSW）；后端接口一就绪即切真实 API。

### 10.2 任务分解（按业务闭环）

| 闭环 | 任务 | 依赖 | Owner |
|---|---|---|---|
| L0 基础 | 仓库/Compose/迁移/auth/错误体系/日志 | — | A |
| L0-F 基础前端 | Vue 骨架/登录/布局/Mock | L0 | C |
| C1 计划闭环 | 计划+需求 CRUD 双端 | L0 | B(后端)/C(前端) |
| C2 材料与档案 | 上传/解析/信息项/候选确认/差异 | L0+C1 | A(后端)/C(前端) |
| C3 Agent 提取 | jobs 表/Worker/Pydantic AI/extract_material/断言 | C2 | A |
| C4 看房 | 记录/清单/观察/organize/处置 | C2 | B/C |
| C5 沟通承诺 | 记录/版本/claims/五档处置 | C2/C3 | B/C |
| C6 比较 | 方案/维度/generate/快照/stale | C2 | B/C |
| C7 合同核对 | 两步式/十项/逐项处置 | C5 | B/C |
| C8 问题 | CRUD/三态/links | C2 | B |
| C9 演示与后台 | 种子/重置/监控/清理任务；后台 A01／A03／A04／A05 四页（D-103；A02／A06 保留不实现） | C3 | A/B |
| C10 部署 | 本地 Compose/备份/局域网访问 | L0 | B |

### 10.3 周里程碑与验收标准

| 周 | 里程碑 | 交付物 | 验收标准 |
|---|---|---|---|
| W1 | **M1 T0 可访问** | 仓库+Compose+迁移 0001+登录+计划/房源 CRUD+前端骨架+Mock/种子 | **局域网内可登录**（`http://<主机IP>/`）；建计划/房源落库；CI 绿 |
| W2 | **M2 链路 A 演示** | 材料上传/解析/提取 job/候选确认/差异/档案页；墨刀链路 A | 端到端：上传→候选→确认→档案可见；Agent 失败回退演示 |
| W3 | **M3 双链路+比较+核对** | 沟通/条目处置/看房/问题/比较/十项核对；前端全部主要页 | 链路 B 端到端；比较快照+过期；D-100 资格展示正确 |
| W4 | **M4 验收版** | 后台 A01／A03／A04／A05（D-103）/演示重置/清理任务/列级权限/E2E 脚本/移动适配/两份说明书 PDF/博客素材 | 验收场景一至八通过；**局域网稳定运行**；备份演练完成 |

### 10.4 最小可交付版本（MDV）与可推迟项

- **MDV（缺一不可）**：认证（含开放注册 D-105）、计划/需求、房源、材料上传＋文本提取＋候选确认、差异处理、来源修改待复核处置（D-104）、看房记录＋整理、沟通＋承诺处置、比较生成、十项核对、演示种子/重置、**局域网可访问部署**。
- **可推迟（不影响演示）**：比较摘要按钮（可显示“暂未生成”）、审计日志界面、shelve UI（API 保留）、任务中心聚合页、移动端卡片细节打磨、Playwright E2E、suggest_issues。
- **降级预案**：若 W3 结束链路 B 未通，W4 优先保链路 A＋比较的演示完整性与文档，核对页展示手工摘录模式。

### 10.5 第一条端到端闭环（推荐先行）

登录→建计划→建房源→上传 txt 材料→自动提取→轮询 job→候选确认 1 条→（可选）第二房源→比较生成→查看结果含徽标。该闭环打通 API/Worker/LLM/前端轮询/确认事务全部技术风险点，是后续一切扩展的基座。

### 10.6 接口契约/Mock/联调节点

- 契约：阶段五端点表→FastAPI 实现→OpenAPI 导出→前端类型再生成（每次后端合并触发）。
- Mock：前端在 `src/api/client.ts` 用 `VITE_USE_MOCK`＋`mock/fixtures/*.json` 先行（A4，不使用 MSW）；后端就绪即切真实 API（M1/M2 两个切换点）。
- 联调节点：M1（认证+计划）、M2（提取+确认）、M3（链路 B+比较+核对）各一次全链回归。

---

## 11. 与原型 Demo 和课程交付材料衔接

### 11.1 系统设计说明书汇编映射

| 说明书章节 | 素材来源 |
|---|---|
| 1 引言与设计依据 | 总纲 V1.2＋需求分析 V1.2 摘编 |
| 2 领域模型 | 阶段一收敛稿（23 对象/INV/图） |
| 3 系统总体架构 | 阶段二 §3–§5＋架构图 |
| 4 模块划分与职责 | 阶段二 §4＋阶段五 §2–§3 |
| 5 核心业务流程 | 阶段三 §3–§6＋流程图 |
| 6 Agent 设计 | 阶段三 §5＋阶段二 §7 |
| 7 接口与数据交互 | 阶段五全文（API 表＋端到端流） |
| 8 技术选型与实现 | 阶段二 §8＋本稿 §3–§7 |
| 9 部署与运行 | 阶段二 §9＋本稿 §9 |

### 11.2 数据库设计说明书

阶段四方案直接汇编：映射（§2）→表结构（§3）→关系约束（§4）→生命周期（§5）→索引（§6）→事务（§7）→初始化迁移（§8）→角色权限（§8.5）→风险（§9）；补 ER 图与字段说明成稿。

### 11.3 原型 Demo 实施

- 依据：**页面清单《RentMate 页面清单与页面关系分析》的 33 页（27 前台＋6 后台）**及其数据需求；四条可点击链（阶段五 §8.3）。阶段五 §8.1 的 20 屏清单为初版口径，仅作接口映射参考。
- 节奏：C 在墨刀并行制作——W1 登录/空间/计划/房源（链路 A 前半）；W2 候选确认/差异/看房（链路 A 后半）；W3 沟通/核对/比较（链路 B）；W4 后台 5 页＋细节标注。原型页数据字段以阶段五 §8.1“数据需求”列为准，与真实 API 同构，降低 Demo→开发的二义性。
- 与开发并行点：每页原型完成即对应前端真实页开发的验收参照；Demo 链接 W3 末可对外。

### 11.4 阶段七联合验收清单（预告）

两份说明书 PDF/博客/仓库贡献记录、原型链接可达、部署地址＋演示账号、验收场景一至八演示录像/脚本、测试报告摘要（§8 P0 用例结果）、备份恢复演练记录、越权/幂等专项测试结果。

---

## 12. 风险与待项目组决策

### 12.1 风险与缓解

| 风险 | 缓解 |
|---|---|
| 29 表×3–4 周 | 按 C1→C9 闭环交付；MDV 优先；表迁移按模块拆分 |
| Pydantic AI v2＋服务商兼容 | 开发前跑阶段二 §8.6 验证；不合格退回 OpenAI SDK＋Pydantic（AgentGateway 可替换） |
| 列级权限与 ORM 冲突 | 只 UPDATE 脏字段；权限脚本与迁移同评审；测试覆盖 |
| 前端页面单人量 | 以统一 API Client＋`VITE_USE_MOCK`＋fixture 提前并行（A4）；MDV 页优先；后台页可后置 |
| 模型输出质量 | 五层校验＋人工兜底；演示数据覆盖失败路径 |
| 局域网访问受限（跨网段、防火墙、演示机与验收机不同网络） | 提前确认端口放行；验证机与演示机同网段；D2 即完成一次部署复演 |

### 12.2 待项目组决策（技术/部署类）

1. ~~**部署区域与域名**~~ **【已确认 · 2026-11-26】** 本地 Docker Compose＋校园网局域网访问；不采购服务器、不购买域名、不做 ICP 备案、不启用公网 TLS。详见 §9.3。
2. ~~**开放注册策略**：开放注册 vs 邀请/仅演示账号。~~ **【已确认·2026-11-26·D-105】** Alpha 阶段开放基础注册（`{email, password, display_name}`，Argon2 哈希，唯一校验 422），不纳入邮箱/短信验证与密码找回；由 `ALLOW_REGISTER` 开关控制，演示账号并存。详见《RentMate Alpha 基线决策记录_2026-11-26.md》§2.3。
3. **PostgreSQL 大版本**：16/17（默认）vs 18（需验证驱动/云镜像）。建议 16/17 起步。
4. **模型服务商确认**：按阶段二 §8.6 用实际 Key 完成兼容性验证后锁定（额度已在手）。

**既有待确认（不重开）**：B′ 材料替换 P0/P1；C6 比较映射。**暂行处理**：B′——P0 无替换入口，`materials` 结构已留 `material_versions` 扩展位；C6——比较展示映射在 `comparison` 应用层按现行需求稿规则实现，`snapshot_version=1`，确认后仅改映射函数。

### 12.3 与阶段一至五的冲突核查结论

未发现冲突。两处实现级确认（非冲突）：①材料删除事务先读取并固化 `storage_key`，再置墓碑/清列/解链并最后入队清理任务；payload 已保存路径，顺序不影响清理；②`verification_items.archive_item_id` 与 `comparison_plan_properties` 的跨计划校验由应用事务＋巡检承担（阶段四已注明）。

---

## 13. 阶段五四项建议的实现规范落点

1. **shelve**：`PATCH /requirements/{rid} {"status":"shelved"}`；`requirements.status` CHECK 含 `shelved`；shelved 需求在 `RequirementQuery.forChecklist/forComparison` 中被过滤，不参与新比较/新清单；历史快照不受影响。
2. **dispose 幂等**：同 action 重复提交→200 返回当前条目（不重复副作用）；不同 action 或终态后改处置→409 `STATE_ILLEGAL`；`disposition` 终态不可变由 `extracted_claims` CHECK＋应用守卫保证。
3. **摘要重新生成与过期**：`POST /results/{rid}/summarize` 每次生成新 `comparison_summaries` 记录（追加不覆盖）；结果 `stale_at` 置位后仍可生成（摘要标注过期语境）；前端展示 `created_at` 最新一条＋“可能过期”徽标；在跑摘要任务不因 stale 取消。
4. **核对创建 Idempotency-Key**：`POST /verifications` 必带头；`enqueue_key=hash(task_type,material_id,key)`；重复提交返回既有任务（`replayed=true`）；十行同事务初始化＋count=10 校验。
