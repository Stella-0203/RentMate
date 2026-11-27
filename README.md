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

后端从仓库根目录或 `backend/` 下的 `.env` 读取配置。会话绝对有效期和闲置续期对应 `SESSION_ABSOLUTE_TTL_SECONDS` 与 `SESSION_IDLE_TTL_SECONDS`。这两项尚未冻结，示例里保持不设置，程序不会自行填入时长。`COOKIE_SECURE` 可以按环境关闭。CSRF 与 Origin 校验没有关闭开关。

前端构建读取仓库根目录 `.env` 里的 `VITE_API_BASE`。留空时，开发服务器把 `/api` 和 `/healthz` 代理到 `127.0.0.1:8000`。

## 数据库

在仓库根目录启动 PostgreSQL 16：

```powershell
docker compose -f ops/docker-compose.yml up -d
```

当前 Compose 只有数据库。接口进程、Worker、Caddy 和备份不在这个文件里。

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

Sprint 0 的 Worker 会读取数据库和存储配置，然后保持空闲。它不领取、不执行任务。用 Ctrl+C 停止。

## 数据库迁移

在 `backend/` 目录、已激活虚拟环境、并且 `.env` 已配置时运行：

```powershell
alembic upgrade head
```

当前只有修订 `0001_sprint0_base`，建立 `users`、`user_sessions`、`rental_plans`、`agent_jobs`。`rental_plans` 存在是因为任务表的 `plan_id` 外键指向它。其余业务表没有生成。测试和运行都不使用 `Base.metadata.create_all()`。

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

这组测试不连接可用的业务库，也不建表。对真实 PostgreSQL 的迁移用上一节的 Alembic 命令执行。
