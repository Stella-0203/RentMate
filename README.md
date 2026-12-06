# RentMate

RentMate 是一个租房信息整理与核对工具。当前仓库处于 Sprint 0：后端、前端和本地数据库骨架已经能启动，业务模块 M01～M12 尚未实现。

## 技术栈

- 后端：Python 3.12、FastAPI、Pydantic v2、Uvicorn、SQLAlchemy 2、Alembic、PostgreSQL 16
- 前端：Vue 3、TypeScript、Vite、Pinia、Vue Router、Element Plus
- 后台作业：独立 Python 进程，不使用 Celery 或 Redis

## 目录结构

```text
backend/    FastAPI、Worker、Alembic 与测试
frontend/   Vue 应用
ops/        本地 PostgreSQL 16 的 Docker Compose
docs/       已有设计与开发准备文档
mock/       已有接口模拟数据
```

内层 `RentMate/` 是历史 PyCharm 目录，不参与新工程。

## 本地环境要求

- Python 3.12
- Node.js 与 npm
- Docker Compose（用于启动 PostgreSQL 16）

数据库口令只放在本机 `.env` 中。仓库里的 `.env.example` 使用占位口令 `change-me`。

## 环境变量

在仓库根目录把 `.env.example` 复制为 `.env`，再按本机情况修改。不要提交 `.env`。

后端从仓库根目录或 `backend/` 下的 `.env` 读取配置。会话绝对有效期和闲置续期对应 `SESSION_ABSOLUTE_TTL_SECONDS` 与 `SESSION_IDLE_TTL_SECONDS`。这两项尚未冻结，示例里保持不设置，程序不会自行填入时长。`COOKIE_SECURE` 可以按环境关闭。

数据库连接分离为 `DATABASE_URL`（`rentmate_app`，API/Worker）与 `DATABASE_URL_MIGRATOR`（`rentmate_migrator`，仅 Alembic）。`ALLOWED_ORIGINS` 必须列出浏览器访问的精确来源（`scheme://host[:port]`，如 `http://localhost:5173`、局域网 IP）；空值会使应用启动失败，不会关闭校验。CSRF 与 Origin/Referer 校验没有关闭开关；登录/注册/登出也执行来源校验，业务写请求同时保留 CSRF 双提交。

前端构建读取仓库根目录 `.env` 里的 `VITE_API_BASE`。留空时，开发服务器把 `/api` 和 `/healthz` 代理到 `127.0.0.1:8000`。

## 数据库

在仓库根目录启动 PostgreSQL 16：

```powershell
docker compose -f ops/docker-compose.yml up -d
```

当前 Compose 只有数据库。接口进程、Worker、Caddy 和备份不在这个文件里。

首次部署或角色变更后，先以超级用户执行一次性角色 bootstrap（每个数据库一次；不要把密码写进仓库）：

```powershell
Get-Content ops/init_roles.sql -Raw | docker exec -i rentmate-db psql -U rentmate -d rentmate -v db_name=rentmate -v app_password=<app-password> -v migrator_password=<migrator-password> -f -
```

随后按“数据库迁移”一节的顺序，用 `DATABASE_URL_MIGRATOR` 执行 `alembic upgrade head`，再启动 API/Worker。角色 bootstrap 会把 public 表的 owner 转给 `rentmate_migrator`；应用角色不拥有表，也不拥有 DDL 权限。

## 后端

```powershell
cd backend
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

健康检查是 `GET /healthz`。数据库和存储目录都可用时返回 200，否则返回 503，并在 JSON 里给出两项检查结果。

## Worker

在 `backend/` 目录、已激活虚拟环境时运行：

```powershell
python -m app.worker_main
```

Worker 使用 `DATABASE_URL`（`rentmate_app`）领取并执行已注册任务：`cleanup_material_file`、`extract_material`、`extract_commitments`、`organize_observation`、`extract_contract_items`。`LLM_ENABLED=true` 时启动前必须有可用的模型配置；不启用模型时，Agent 任务保持排队而不会被伪完成。用 Ctrl+C 停止。

## 数据库迁移

在 `backend/` 目录、已激活虚拟环境、并且 `.env` 已配置时运行：

```powershell
alembic upgrade head
```

当前迁移头为 `0016_role_grants`（业务表 28 张＋`alembic_version`）。Alembic 只使用 `DATABASE_URL_MIGRATOR`；该变量缺失会直接报错，不会回退到应用连接。不要在生产/测试中把应用 URL 当作迁移 URL。测试和运行都不使用 `Base.metadata.create_all()`。

查看当前修订：

```powershell
alembic current
```

离线查看将要执行的 SQL：

```powershell
alembic upgrade head --sql
```

## 前端

```powershell
cd frontend
npm install
npm run dev
```

开发地址是 `http://127.0.0.1:5173`。生产构建：

```powershell
npm run build
```

产物在 `frontend/dist/`。当前页面只确认六条路由可以打开，不包含业务功能。Pinia 已接入，没有存放页面业务数据。Element Plus 使用中文语言包，并只注册骨架页面用到的组件。

## 测试

```powershell
cd backend
pytest
```

测试默认连接独立的 `rentmate_test`（见 `backend/tests/conftest.py`），并期望它已在 `0016_role_grants`。测试 fixture/清理使用管理员连接；`test_app_role_smoke.py` 使用 `DATABASE_URL_APP` 连接 `rentmate_app` 验证运行时权限。严禁把测试 `DATABASE_URL` 指向开发库。
