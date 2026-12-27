# RentMate

RentMate 是一个面向租房者、以 Agent 为辅助能力的租房全流程信息整理与核对工具：把分散的房源材料、看房记录、沟通记录和合同文本整理到同一套房源下，保留来源与变更历史，辅助用户完成信息确认、比较、问题跟踪和签约前核对。

**当前交付定位**：`release-1.0` 分支是本地集成的发布候选版本，已整合 M01–M12 后端模块（按各模块冻结范围实现，部分原设计扩展未纳入，详见下方范围说明）、现代 Vue 前端、本地 PostgreSQL 数据库与 Agent 作业链路（真实 LLM 默认关闭），用于本地开发、演示和课程交付。**它不是生产部署模板，也不代表已通过生产上线验收**；本地演示环境与演示数据不能当作生产环境使用。

## 技术栈

- 后端：Python 3.12、FastAPI、Pydantic v2、Uvicorn、SQLAlchemy 2、Alembic、PostgreSQL 16、psycopg、argon2-cffi、pypdf、python-docx
- 前端：Vue 3、TypeScript、Vite 7、Pinia、Vue Router、Element Plus、Vitest、@vue/test-utils、jsdom
- 后台作业：独立 Python 进程轮询 PostgreSQL 任务表，不使用 Celery 或 Redis
- Agent：仅在 `LLM_ENABLED=true` 且配置 DeepSeek 凭据时启用 OpenAI 兼容调用（`openai` SDK），默认关闭

## 目录结构

```text
backend/    FastAPI API、Worker、Alembic 迁移（0001–0017）、后端测试与 scripts/
frontend/   Vue 3 前端（Vite 开发服务器与 Vitest 单测）
mock/       前端 Mock 接口 fixtures（schema 与契约对齐）
ops/        本地 PostgreSQL 16 Docker Compose 与角色初始化 SQL
docs/       设计与开发准备文档（部分为早期历史快照，当前状态以本 README 为准）
deliverables/ 课程交付设计说明书与图表
_review/    各阶段审计、实施与验收报告（其中 Release/ 为本次发布收口报告）
data/       本地数据、上传文件与运行期临时目录（已由 .gitignore 忽略）
```

内层 `RentMate/` 是历史 PyCharm 目录，不参与当前工程。

## 当前交付范围与已实现模块

下表按当前代码已实现的能力列出 M01–M12 的实际范围；模块编号存在不等于原始设计的全部功能均已完成，冻结边界与未实现项见各条及下方「模块边界说明」：

| 模块 | 当前实现 |
|---|---|
| M01 身份与登录 | 注册、登录、登出、当前用户；HttpOnly 会话 Cookie 与非 HttpOnly CSRF Cookie 双提交；`user` / `admin` 角色；`/api/v1/auth/*`；T-1 会话时长未冻结，默认不设绝对/闲置过期 |
| M02 租房计划与需求 | 租房计划创建/查看/编辑（无删除路由）；需求新增/查看/编辑/软删除与暂搁（暂搁不可恢复为 active）；计划需求数与房源数派生计数 |
| M03 房源管理 | 计划下房源创建/查看/编辑及四态状态修改（无删除路由）；房源总览与材料/待确认/问题等派生计数 |
| M04 材料与信息档案 | 文本/PDF/Word 上传与解析、文本粘贴；解析成功入队提取，解析失败置 `parse_failed`；**图片仅保存为 `stored`（saved-only，不解析、不提取、无 AgentJob）**；材料下载、墓碑删除与 cleanup 任务、材料关联；信息项手动创建与确认/排除/恢复/待复核处理；来源断言、历史、差异记录与处理；材料候选查询与重新提取 |
| M05 看房记录 | 看房记录创建/查看/编辑（创建时生成检查清单快照，可整份替换）；追加文字观察；触发 `organize_observation` 整理任务（只入队）；观察图片经材料上传关联（材料仅保存） |
| M06 沟通记录 | 沟通记录创建/查看；不可变版本追加（每版本自动入队 `extract_commitments`）；沟通附件材料关联（图片仅保存） |
| M07 提取与条目处置 | `ExtractedClaim` 当前轮/历史轮查询（历史轮只读）；五种处置动作（入档 `archive`、创建问题 `create_issue`、关联问题 `link_issue`、保留 `keep`、忽略 `ignore`）；资格派生与沟通版本复核；看房条目不支持 `link_issue` |
| M08 合同条款核对 | 固定十项清单核对任务创建/查询/重核（仅 `failed`/`cancelled` 任务可重核）、逐项处置（`accept`/`modify`/`ignore`/`manual`）、档案关联/解除、与 `extract_contract_items` 摘录联动；自动档案关联仅按 `item_code` 精确匹配，不做名称/语义/模糊匹配 |
| M09 问题跟踪 | 问题三态（`tracking`/`resolved`/`closed_unresolved`）、依据关联、追加处理日志；不包含问题优先级字段 |
| M10 多房源比较 | P0 范围 CMP-01～09：比较方案、参与房源、默认/自定义维度增删排序、同步生成不可变快照 v1（`CMP-07`，支持 `Idempotency-Key` 重放）、读取时派生 `stale`、结果列表/详情；仅硬性需求参与匹配（明确不符合优先于不确定，偏好仅展示实际值，无有效需求不产出匹配结论）；多条件按条件分行不折叠（同条件多值→`no_info` 并披露多候选）；`recheck` 按 P-3 映射；**P1 的 `CMP-10` 异步摘要未实现** |
| M11 Agent 任务与后台作业 | PostgreSQL Job 队列（领取、租约、fencing、重试、幂等键）、任务查询 API、独立 Worker、模型网关、按 Job 调用预算与审计字段；仅 `LLM_ENABLED=true` 时注册 4 个 Agent 任务，默认只注册清理任务 |
| M12 后台管理 | 按 D-111 仅实现只读运维后台：`GET /api/v1/admin/overview`（聚合计数与任务健康，不含正文/用户标识）与 `GET /api/v1/admin/jobs`（跨用户任务安全摘要白名单，不含 payload/result/原始错误/用户标识）；仅 `admin` 可访问；**不提供 reset、retry、cancel、delete、用户管理或审计日志等写操作/接口** |

**模块边界说明**：

- **M04 图片材料（saved-only / `stored`）**：图片上传只保存原件并设置 `parse_status="stored"`，**不是 `pending` 也不是 `parsed`**；`parse_error` 与 `latest_job` 均为 `null`，不解析、不提取、不产生 `extract_material` AgentJob；对图片调用重新提取返回 `409 STATE_ILLEGAL`（“仅保存，暂不解析”）。图片仍可下载、建立/解除引用和删除（删除入队 cleanup）。M12 概览的 `materials.pending` 只统计未墓碑且 `parse_status='pending'` 的材料，不含 `stored` 图片。
- **M10 冻结范围**：按项目冻结 P-1～P-4 实现 P0 的 CMP-01～CMP-09；默认维度为 `rent_monthly`（租金）与 `deposit_amount`（押金）；快照 `snapshot_version=1` 在同步事务中不可变保存，`stale` 在读取时按需求/信息项/维度时间信号派生（`stale_at`/`stale_reason` 列保留但不写入）；不提供评分、权重、排名或唯一推荐；`CMP-10` 异步摘要属于 P1 暂缓范围，未实现。
- **M12 只读后台与 Mock 演示重置**：M12 定位为只读运维后台 + 无副作用演示交互；后端只提供 A01 概览与 A05 任务监控两个只读查询，不提供真实演示数据重置、任务取消/重试/删除等写操作。前端的“演示数据”重置仅在 Mock 开发模式出现，只重置前端内存中的 Mock 数据，不修改真实后端或数据库。
- **其他冻结边界**：M02 无计划删除路由、需求暂搁不可逆；M03 无房源删除路由；M05 观察整理只入队不改写记录；M08 仅固定十项清单且仅失败/取消任务可重核；M09 日志为只追加记录。

前端已实现页面与路由：

- `/auth` 登录与注册
- `/plans` 我的计划
- `/plans/:planId` 计划工作台
- `/plans/:planId/properties/:pid` 房源工作台（材料、档案、看房、沟通、问题、核对、比较等页签与抽屉）
- `/plans/:planId/comparisons/:cid` 比较方案与结果
- `/admin` 后台概览与任务监控（只读管理页，管理员可见；Mock 模式额外显示“演示数据”页签，该页签只重置前端 Mock 内存数据）
- `/unavailable` 服务不可用恢复页、404 兜底页

不在当前第一版范围或未实现：房源搜索/全网抓取/自动联系、在线签约、区域分析与推荐、复杂报告导出、后台任务取消/重试/删除操作、后台用户管理与审计页面（AUTH-05、ADM-04/05/06）、真实后端的演示数据重置接口（`POST /api/v1/admin/demo/reset` 未实现，仅 Mock 模式提供前端演示工具）。M12 范围以 D-111 为准。

## Agent 工作链路与用户确认边界

```text
可解析材料上传/粘贴、沟通新版本、看房观察、合同材料
        ↓ 创建 AgentJob（PostgreSQL，幂等键去重）
后端 API 返回 job_id，任务状态 queued
        ↓（可选）cd backend && python -m app.worker_main
Worker 领取任务（租约 + worker_id fencing）并调用已注册处理器
        ↓
待确认候选信息 / 待处置 Claim / 核对摘录
        ↓
用户在页面确认、修改、排除、处置（或关联问题 / 档案）
```

- `LLM_ENABLED=true` 时 Worker 注册以下 4 个 Agent 任务类型：`extract_material`、`extract_commitments`、`organize_observation`、`extract_contract_items`；提示词版本为 `agent4.5`。`LLM_ENABLED=false` 时只注册 `cleanup_material_file`。图片材料不产生 `extract_material` AgentJob。
- **落点与用户确认边界**：`extract_material` 只写入 `pending` 信息项与来源断言（M04）；`extract_commitments` / `organize_observation` 只写入 `pending` 的 `ExtractedClaim`（M07）；`extract_contract_items` 只填充尚未处置的核对项摘录（M08），不改变用户处置。Agent 输出不会直接写成已确认档案；只有用户执行确认/处置动作后才会进入有效档案、问题或档案关联。页面展示保留原始材料、原文摘录与证据定位。
- **默认关闭与启用校验（fail-closed）**：`LLM_ENABLED=false` 时 Agent 任务保持 `queued`，不会被伪完成；启用 `LLM_ENABLED=true` 时 Worker 启动前校验 `LLM_PROVIDER=deepseek`、`LLM_API_KEY`、`LLM_MODEL` 和 `openai` 依赖，任一缺失或 `extract_material` 处理器未注册即启动失败。
- 每个 Job 的模型调用次数受 `LLM_MAX_CALLS_PER_JOB` 硬预算限制，默认 `1`（初始调用一次，不自动做修复/重试）；调高预算需明确决定。
- 任务查询：`GET /api/v1/jobs/{job_id}`、`GET /api/v1/jobs?target_type=<type>&target_id=<id>`。
- 真实 LLM 调用**不是默认启动步骤**，默认流程不启动 Worker、不调用真实 LLM、不执行迁移；真实 DeepSeek E2E 脚本 `backend/tests/e2e/real_deepseek_e2e.py` 由 `RENTMATE_E2E_*` 环境变量显式门控并使用隔离数据库与 API Key；`backend/tests/e2e/` 中其余 Fake/守卫测试随全量 pytest 自动收集。

## 本地环境要求与前置条件

已在本机验证的版本：Python 3.12.10、Node.js v22.23.5、npm 10.9.9、PostgreSQL 16（Docker 镜像 `postgres:16-alpine`）。

- 后端虚拟环境与依赖：`backend/.venv`（Python 3.12，按 `backend/pyproject.toml` 安装）
- 前端依赖：`frontend/node_modules`（按 `frontend/package-lock.json` 安装）
- 本地数据库：Docker + Docker Compose 启动 `ops/docker-compose.yml` 的 PostgreSQL 16（容器名 `rentmate-db`，监听 `127.0.0.1:5432`）
- 测试数据库：单独创建 `rentmate_test`，并升级到当前迁移头 `0017_extract_job_active`（测试会 fail-closed 校验数据库名）
- 角色：`rentmate_app`（API/Worker 使用）与 `rentmate_migrator`（Alembic 与管理员脚本使用），通过 `ops/init_roles.sql` 初始化
- 本地 `.env`：从仓库根目录 `.env.example` 复制并按本机修改；**不要提交 `.env`**
- 前端开发服务器默认使用 Mock；连接真实后端需要显式设置 `VITE_USE_MOCK=false`（见“前端”）

## 环境变量

后端开发入口（`uvicorn app.main:app`）与 Worker 从仓库根目录 `.env` 以及 `backend/.env`（如存在）读取配置；P1.2 正式入口 `python -m app.production` **不读取**上述 `.env`，只使用显式 `--env-file` 与进程环境变量。前端 Vite 的 `envDir` 指向仓库根目录，因此前端读取根目录 `.env`，不读取 `frontend/.env`。

### 后端与 Worker

| 变量 | 默认值 / 约束 | 说明 |
|---|---|---|
| `APP_ENV` | `local` | 运行环境标记 |
| `DATABASE_URL` | 必填 | API/Worker 使用的 `rentmate_app` 连接，如 `postgresql+psycopg://rentmate_app:<password>@127.0.0.1:5432/rentmate` |
| `DATABASE_URL_MIGRATOR` | 迁移与管理脚本需要 | 仅 Alembic 与 `scripts.create_admin` 使用 `rentmate_migrator` 连接；缺失会报错，不回退到应用连接 |
| `STORAGE_DIR` | `./data/uploads` | 本地文件存储目录；相对路径按仓库根目录解析 |
| `FRONTEND_DIST_DIR` | `frontend/dist` | P1.2 生产静态目录（构建产物 dist 或独立 web 目录）；相对路径按仓库/发布包根目录解析。正式入口要求其中存在 `index.html` 与非空 `assets/`；开发入口 `uvicorn app.main:app` 保持纯 API 模式 |
| `MAX_UPLOAD_MB` | `20` | 单文件上传大小上限（MB） |
| `ALLOW_REGISTER` | `true` | 是否开放基础注册（D-105 默认开放） |
| `COOKIE_SECURE` | `false` | 本地 HTTP 可关闭；HTTPS 部署应开启 |
| `SESSION_ABSOLUTE_TTL_SECONDS` | 未设置 | 会话绝对有效期；T-1 未冻结，程序不会自动填入时长，未设置时使用无绝对过期 |
| `SESSION_IDLE_TTL_SECONDS` | 未设置 | 会话闲置有效期；未设置时不启用闲置过期 |
| `SESSION_TOUCH_INTERVAL_SECONDS` | `60` | 会话续期节流间隔；若设置闲置 TTL，必须 `≤ SESSION_IDLE_TTL_SECONDS / 5` |
| `PARSE_MAX_CONCURRENCY` | `2` | 文档解析线程池并发上限（1–32） |
| `PARSE_QUEUE_TIMEOUT_SECONDS` | `5` | 文档解析排队超时 |
| `ALLOWED_ORIGINS` | 必填、非空 | 逗号分隔的精确来源（`scheme://host[:port]`），如 `http://localhost:5173,http://127.0.0.1:5173`；为空时应用启动失败。Origin/Referer 校验与 CSRF 双提交没有关闭开关 |
| `LLM_ENABLED` | `false` | 是否启用真实模型调用；默认关闭 |
| `LLM_PROVIDER` | `deepseek` | 仅支持 `deepseek`；`LLM_ENABLED=true` 时生效 |
| `LLM_API_KEY` | 空 | `LLM_ENABLED=true` 时必填 |
| `LLM_BASE_URL` | `https://api.deepseek.com` | DeepSeek OpenAI 兼容端点 |
| `LLM_MODEL` | 空（`.env.example` 示例为 `deepseek-flash`） | `LLM_ENABLED=true` 时必填 |
| `LLM_MAX_CALLS_PER_JOB` | `1` | 单个 Job 的模型调用硬预算（1–20） |

说明：

- 登录/注册/登出也执行 Origin/Referer 来源校验；登录与注册不新增 CSRF 要求，登出与所有业务写请求需要 `X-CSRF-Token`（值取自非 HttpOnly 的 `csrf_token` Cookie）。
- `.env.example` 当前列出 `VITE_API_BASE`；`VITE_USE_MOCK`、`VITE_REAL_API` 由 `frontend/src/config.ts` 读取，可按需加入本机根目录 `.env`。

### 前端

| 变量 | 默认值 / 约束 | 说明 |
|---|---|---|
| `VITE_API_BASE` | 空 | 真实 API 基址；留空时开发服务器把 `/api` 与 `/healthz` 代理到 `http://127.0.0.1:8000` |
| `VITE_USE_MOCK` | 未设置时：开发模式 `true`，生产模式 `false` | 显式 `true` / `false` 覆盖默认值；非法值会直接抛错。**本地连接真实后端必须设为 `false`**（或通过 `VITE_REAL_API` 混合模式）。**正式交付构建拒绝 `VITE_USE_MOCK=true`**，Mock 仅在开发/Vitest 中生效 |
| `VITE_REAL_API` | 空 | 混合模式清单，逗号分隔的 `"METHOD /path"`（如 `GET /plans`）。认证四接口 `POST /auth/login`、`POST /auth/register`、`GET /auth/me`、`POST /auth/logout` 必须同时配置或同时省略 |
| `VITE_DEV_ADMIN_EMAIL` / `VITE_DEV_ADMIN_PASSWORD` | 空 | 仅在开发模式 + Mock 且显式设置时用于登录页管理员测试账号填充；真实模式不展示 |

## 本地数据库与角色初始化

在仓库根目录启动 PostgreSQL 16：

```powershell
docker compose -f ops/docker-compose.yml up -d
```

当前 Compose 只包含数据库（不包含 API、Worker、Caddy 或备份服务）。容器默认数据库为 `rentmate`，超级用户为 `rentmate`。

首次部署或角色变更后，以超级用户执行一次性角色 bootstrap（每个数据库一次；口令通过变量传入，不要写入仓库）：

```powershell
Get-Content ops/init_roles.sql -Raw | docker exec -i rentmate-db psql -U rentmate -d rentmate -v db_name=rentmate -v app_password=<app-password> -v migrator_password=<migrator-password> -f -
```

脚本会创建或规范化 `rentmate_app` / `rentmate_migrator` 角色、授予 schema 权限，并把已有 public 对象的所有者转给 `rentmate_migrator`。表级最小权限由 Alembic 迁移 `0016_role_grants` 授予；应用角色不拥有表，也不拥有 DDL 权限。请让 `.env` 中的口令与 bootstrap 使用的口令一致。

如需运行后端数据库测试，创建独立测试库并同样执行角色 bootstrap：

```powershell
docker exec -i rentmate-db psql -U rentmate -d postgres -c "CREATE DATABASE rentmate_test"
Get-Content ops/init_roles.sql -Raw | docker exec -i rentmate-db psql -U rentmate -d rentmate_test -v db_name=rentmate_test -v app_password=<app-password> -v migrator_password=<migrator-password> -f -
```

测试库需单独升级到 `0017_extract_job_active`（见“数据库迁移”，并把 `DATABASE_URL_MIGRATOR` 指向 `rentmate_test` 后执行迁移）。本地演示环境可使用独立演示数据库（例如本机已有的 `rentmate_demo`），但演示库与演示数据仅用于本地演示，**不是生产环境**。

## 数据库迁移

迁移文件位于 `backend/alembic/versions/`，包含 `0001_sprint0_base` 到 `0017_extract_job_active`。当前迁移头为 **`0017_extract_job_active`**，共 28 张业务表＋`alembic_version`（29 张表）。

在 `backend/` 目录、已激活虚拟环境、且 `.env` 中 `DATABASE_URL_MIGRATOR` 已配置时执行：

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
alembic upgrade head
```

- Alembic 只使用 `DATABASE_URL_MIGRATOR`；该变量缺失会直接报错，不会回退到应用连接。
- 测试和运行都不使用 `Base.metadata.create_all()`。
- `0017_extract_job_active` 升级前会检查是否存在重复的 active `extract_material` 任务；发现重复会拒绝升级且不改写数据，需先处理重复任务。该检查需要在线连接数据库，**不适用于离线 `alembic upgrade head --sql`**。
- 不要在生产、测试或演示中把应用连接 URL 当作迁移连接 URL。

查看当前修订：

```powershell
alembic current
```

## 后端启动

```powershell
cd backend
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

- 健康检查：`GET http://127.0.0.1:8000/healthz`（同时检查数据库与存储目录；正常返回 200，任一不可用返回 503 并给出 `checks`）；`GET http://127.0.0.1:8000/livez` 只检查进程存活，不访问数据库或存储。
- 业务 API 前缀为 `/api/v1`，接口契约见 `API_CONTRACT_V1.md`、`API_OPENAPI_V1.yaml`、`ENUM_DICTIONARY_V1.md`、`ERROR_CODE_V1.md`。
- 启动前需完成数据库迁移、角色初始化，并在根目录 `.env` 设置 `DATABASE_URL` 与 `ALLOWED_ORIGINS`。`ALLOWED_ORIGINS` 为空会导致应用启动失败。

### 管理员账号

管理员账号通过受控脚本创建或提升，不提供 HTTP 角色管理。脚本使用 `DATABASE_URL_MIGRATOR` 连接数据库：

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
python -m scripts.create_admin --email admin@example.com --display-name 管理员
# 将现有 active 用户提升为管理员：
python -m scripts.create_admin --email user@example.com --display-name 用户 --promote-existing
```

口令通过交互输入或 `--password-stdin` 从 stdin 读取，至少 8 位；不会从命令行参数读取或打印。已存在但处于非 active 状态的用户会被拒绝（A-02 修复）。管理员登录后前端默认进入 `/admin`，普通用户默认进入 `/plans`。

## Agent Worker（可选，默认不启动）

Worker 不是默认启动步骤；正常打开页面和完成人工录入不依赖 Worker。只有需要执行材料文件清理、异步提取或核对任务时才在 `backend/` 目录运行：

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
python -m app.worker_main
```

- Worker 使用 `DATABASE_URL`（`rentmate_app`）领取任务，轮询间隔 1 秒，未注册处理器的任务不会被领取。
- `LLM_ENABLED=false`（默认）：只注册 `cleanup_material_file`；`extract_material`、`extract_commitments`、`organize_observation`、`extract_contract_items` 保持排队，不会伪装成功。
- `LLM_ENABLED=true`：启动前校验 `LLM_PROVIDER=deepseek`、`LLM_API_KEY`、`LLM_MODEL` 及 `openai` 包；缺少配置或 `extract_material` 处理器未注册时直接启动失败。
- 真实 LLM 调用会产生外部请求与费用，默认明确关闭；Ctrl+C 停止。

## 前端启动

```powershell
cd frontend
npm ci
npm run dev
```

- 开发地址：`http://127.0.0.1:5173`（Vite 开发服务器把 `/api` 与 `/healthz` 代理到 `http://127.0.0.1:8000`）。
- **默认 Mock**：`VITE_USE_MOCK` 未设置时开发模式默认 `true`，页面请求由 `mock/fixtures/` 分发；要连接真实后端，请在仓库根目录 `.env` 设置 `VITE_USE_MOCK=false`，并确保后端 `ALLOWED_ORIGINS` 包含 `http://127.0.0.1:5173` 与/或 `http://localhost:5173`，然后重启开发服务器。
- 混合模式：`VITE_USE_MOCK` 保持 `true` 并配置 `VITE_REAL_API`（如 `POST /auth/login,POST /auth/register,GET /auth/me,POST /auth/logout,GET /plans`）；认证四接口必须成组配置，否则加载即报错。真实请求失败不会回退为 Mock 成功。
- 路由守卫：受保护页面需登录；`/admin` 需 `admin` 角色，非管理员重定向回 `/plans`；登录/注册成功后优先使用站内 `redirect`，否则管理员进入 `/admin`、普通用户进入 `/plans`；外部/协议相对 redirect 会被拒绝。

## 生产运行（P1.2：FastAPI 同源托管前端 + API）

目标运行地址为 `http://127.0.0.1:8000`（前端与 API 同源，正式用户运行不需要 Node.js/npm，也不需要 Vite dev 或 `vite preview`）。新入口是 `python -m app.production`，**不会读取仓库根目录或 `backend/.env`**，只读取显式 `--env-file` 与进程环境变量；配置缺失、前端资源缺失或 `LLM_ENABLED=true` 时启动失败，不会静默回退到开发配置或开发服务器。

```powershell
# 1) 构建前端（开发/构建机执行；交付包只需携带构建产物）
cd frontend
npm ci
npm run build
# 2) 准备独立生产配置（示例：production.env，勿提交）
#    APP_ENV=production（入口内部强制）
#    DATABASE_URL=postgresql+psycopg://rentmate_app:<password>@127.0.0.1:5432/<production-db>
#    STORAGE_DIR=<独立上传目录>
#    ALLOWED_ORIGINS=http://127.0.0.1:8000
#    FRONTEND_DIST_DIR=frontend/dist   # 或独立 web 目录/绝对路径
#    LLM_ENABLED=false
# 3) 启动（从不触发 reload、Worker、迁移或 LLM）
cd ..\backend
.\.venv\Scripts\python.exe -m app.production --env-file D:\path\to\production.env --host 127.0.0.1 --port 8000
```

- `FRONTEND_DIST_DIR` 可用 `--web-dir` 覆盖；相对路径按仓库/发布包根目录解析，支持未来 Windows 发布包的独立 `web/` 目录。
- 静态托管只暴露配置目录中的 `index.html`、`favicon.svg` 和 `assets/*`：`index.html` 与 SPA 回退使用 `Cache-Control: no-cache`（避免升级后引用旧资源），`/assets/*` 使用 `max-age=31536000, immutable` 并显式返回 JS/CSS/SVG 等 MIME 类型；缺失的 `/assets/*` 返回 404 JSON，不回退 HTML。
- 路由优先级：`/api/*`、`/healthz`、`/livez`、`/docs`、`/redoc`、`/openapi.json` 保持原语义；只有 GET/HEAD 的页面导航（`/`、`/auth`、`/plans...`、`/admin`、`/unavailable` 等非资源路径）回退到 `index.html` 交给 Vue Router（含前端 404 页）。非 GET/HEAD、`/api/*`、`/assets/*` 与带静态扩展名的路径绝不回退。
- 正式入口默认仅监听 `127.0.0.1:8000`，不启用 reload，不启动 Worker，不执行迁移/重置，不自动开启 LLM；`ALLOWED_ORIGINS` 必须显式包含实际访问来源（如 `http://127.0.0.1:8000`）。
- 开发模式仍使用 `uvicorn app.main:app --host 127.0.0.1 --port 8000` + `npm run dev`（Vite 5173）；测试模式 `create_app(settings)` 默认 `APP_ENV=local` 为纯 API，不受生产静态校验影响。
- 生产构建通过 Vite 插件把开发 Mock 适配器替换为 fail-closed 的正式适配器；`VITE_USE_MOCK=true` 时 `npm run build` 直接失败。开发/Vitest 继续使用原有 Mock 与混合模式能力。

## Windows 个人运行环境（P2 最小可用闭环）

P2 提供面向普通用户的 Windows 脚本入口与独立个人运行环境（预构建前端，用户只需预装 Python 3.12 与 Docker Desktop，不需要 Node.js/npm）：

- 首次安装：运行候选运行目录（本机 P2-R 候选为 `data\candidate\RentMate-1.0.0-p2r`；旧 P2 候选保留）下的 `Install.bat`；自动在 `%LOCALAPPDATA%\RentMate\` 建立配置/上传/日志目录与独立 Python 虚拟环境，创建独立 PostgreSQL 16 Docker 实例（默认 `127.0.0.1:55432`、数据库 `rentmate_personal`、项目 `rentmate-personal`、数据卷 `rentmate-personal-pgdata`），初始化最小权限角色并执行 Alembic 0001–0017。
- 日常启动：`Start.bat`（启动个人数据库与 P1.2 生产入口，健康检查通过后打印/打开访问地址；首选 8000，占用时自动选择空闲备用端口，不终止未知进程）；停止：`Stop.bat`（仅停止受管实例与个人数据库，保留数据卷和上传文件）；诊断：`Check.bat`。
- 配置与隔离：个人配置位于 `%LOCALAPPDATA%\RentMate\config\personal.env`，模板见 `ops\personal\personal.env.example`；启动器移除继承的 `DATABASE_URL*`/`STORAGE_DIR`/`LLM_*` 等变量，生产入口与 Alembic 只读显式个人配置，不读取仓库根 `.env`；`LLM_ENABLED=true` 被拒绝，不创建默认管理员、不启动 Worker。
- 候选运行目录生成：开发/构建机可执行 `python scripts/personal/build_candidate.py --output <空目录> --dist <frontend/dist>`（需先在构建机完成 `npm ci && npm run build`；普通用户运行不需要 Node.js）。
- 详细安装、目录结构、故障处理与隔离验收参数见 `docs/P2_个人运行环境说明.md` 与 `_review/Release/22_RentMate_P2独立环境与Windows自动化安装验收报告.md`、`_review/Release/23_RentMate_P2运行安全与幂等性修复验收报告.md`。

## 测试

### 后端测试（必须从 `backend/` 目录执行）

```powershell
cd backend
.\.venv\Scripts\python.exe -m pytest tests -q -p no:cacheprovider
```

- **2026-12-21 全量结果**：`1071 passed, 0 failed, 0 skipped, 669 warnings`（约 232 秒，退出码 0；来源 `_review/Release/08_后端全量测试报告.md`）。
- 工作目录必须是 `backend/`：部分测试使用相对路径读取 `alembic.ini` 与 `alembic/versions/...`，从仓库根目录直接运行 `pytest backend/tests` 会因相对路径报 6 个失败（非代码缺陷）。
- 测试默认连接独立数据库 `rentmate_test`（`backend/tests/conftest.py` 设定默认 URL，要求数据库名为 `rentmate_test` 且版本满足各测试模块最低要求；当前基线为 `0017_extract_job_active`）。数据库测试在库不可达或库名不符时 fail-closed，不会跳过；纯单元测试不强制依赖 PostgreSQL。
- 如本机数据库口令与 conftest 默认值不同，请在执行前显式设置 `DATABASE_URL`、`DATABASE_URL_MIGRATOR`、`DATABASE_URL_APP`；严禁把测试 URL 指向开发库或演示库。
- 真实 DeepSeek 端到端脚本 `backend/tests/e2e/real_deepseek_e2e.py` 仅在设置 `RENTMATE_E2E_*` 时运行，不属于默认测试步骤；`backend/tests/e2e/` 中的 Fake/守卫测试随全量 pytest 自动收集，不调用真实模型。

### 前端测试与类型检查

```powershell
cd frontend
npm run test
./node_modules/.bin/vue-tsc --noEmit
```

- **2026-12-27 结果（P1.2）**：干净目录 `npm ci` 退出 0；`npm run test`（Vitest）**3 个测试文件 / 12 个测试通过**（`post-auth.spec.ts` 8 + `AppShell.spec.ts` 3 + `mock-adapter.spec.ts` 1）；`vue-tsc --noEmit` 通过；`npm run build` 连续三次退出 0 且产物清单哈希一致；正式构建产物模块图中无开发 Mock 模块与 fixtures（Mock 相关 25 模块 / 231,556 B 已移除）。来源 `_review/Release/21_RentMate_P1.2生产静态托管与运行架构集成报告.md`。
- 历史记录：2026-12-21 曾记录 `npm ci` 成功、Vitest 11/11、`vue-tsc` 通过（`_review/Release/05_前端整合验证报告.md`），当时 Windows 生产构建失败（报告 05/06/07），已由 P1.1 修复并经报告 19/20 验收关闭。

## 当前限制与已知问题

1. **前端生产构建（已解决）**：报告 17 的 B-1 构建阻断已由 P1.1 修复并经报告 19/20 外部验收关闭；P1.2 补充生产静态托管入口与 Mock 生产隔离（报告 21）。当前 `frontend/dist/` 在仓库内仍是历史占位（仅 `favicon.svg`）；正式运行前需按“生产运行（P1.2）”先执行 `npm run build`，并通过 `FRONTEND_DIST_DIR`/`--web-dir` 指向构建产物。历史失败详情见报告 `05`、`06`、`07`、`19`。
2. **真实 LLM 与 Worker 默认关闭**：默认 `LLM_ENABLED=false`、不启动 Worker；未启用时 Agent 任务保持排队，页面只能看到排队状态而不会产生候选内容。真实模型提取质量与完整自动链路不属于默认启动或默认测试范围。
3. **后台管理与演示重置范围**：M12 按 D-111 为只读运维后台；真实后端仅实现 `GET /api/v1/admin/overview` 与 `GET /api/v1/admin/jobs` 两个只读查询，不提供 `POST /api/v1/admin/demo/reset`、任务 retry/cancel/delete、后台用户管理或审计日志接口。前端“演示数据”页签只在 Mock 开发模式出现且只操作前端内存 Mock 数据，不改变真实数据库。
4. **Demo 环境不是生产环境**：本地演示库、演示计划、Mock 数据和本地存储仅用于展示；前端开发默认 Mock 模式使用 `mock/fixtures` 且不连接后端，连接真实后端/本地演示库须设置 `VITE_USE_MOCK=false`。P1.2 已提供单进程同源运行入口（不启动 Worker/LLM/迁移，不包含一键安装脚本、完整部署编排、备份恢复 runbook 或 CI 流水线）。会话 T-1 尚未冻结（`SESSION_*` 默认未设置）；`ALLOWED_ORIGINS` 必须显式配置。
5. **依赖审计提示**：`npm ci` 报告 5 个 moderate 漏洞；未执行 `npm audit fix`，未为处理审计提示而升级依赖或修改 `package-lock.json`（lockfile 更新仅来自前端整合引入 Vitest 测试依赖）。来源报告 05。
6. **历史文档状态**：`docs/development/` 中部分文档是 2026-11 的设计准备或阶段快照，不能作为当前实现状态依据；当前状态以本 README、`CHANGELOG.md` 和 `_review/Release/` 报告为准。
7. **代码注释残留**：`frontend/src/router/index.ts` 中关于 `requiresAdmin` 的注释仍写“预留，当前无路由设置该标记”，实际 `/admin` 已启用该守卫且行为正常；当前未修改该注释（不影响运行行为）。

## 版本与契约

- 代码内版本声明当前为 **`0.1.0`**：
  - `backend/pyproject.toml`（`project.version`）
  - `backend/app/main.py`（FastAPI `version`）
  - `frontend/package.json`（`version`）
  - `frontend/package-lock.json` 根包版本（`version` / `packages[""].version`）
- 仓库没有 `VERSION` 文件、正式发布 Git 标签或既有版本管理规则；分支名 `release-1.0` 是集成分支名称，**不是版本号声明**。本次文档收口没有调整版本号（避免在缺少统一发布规则时擅自引入版本体系，同时保持 `package.json` 与 `package-lock.json` 一致）。正式发布版本号与 Git 标签待发布流程确认后统一更新。
- 契约版本独立于应用版本：`API_CONTRACT_V1.md` 与 `API_OPENAPI_V1.yaml` 为 API v1（OpenAPI `info.version: "1.0.0"` 表示接口契约为 V1），`ENUM_DICTIONARY_V1.md`、`ERROR_CODE_V1.md` 为 v1；Mock fixtures `_version` 为 `v1.2 (2026-12-04 重核)`。

## 变更记录

见 [CHANGELOG.md](CHANGELOG.md)。本次发布候选的验证与审计证据见 `_review/Release/`（01–10 号报告）。
