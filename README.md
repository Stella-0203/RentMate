# RentMate 1.0.0

RentMate 是一款面向租房者的本地租房信息整理与核对工具。它把分散在聊天记录、房源资料、看房笔记和租赁合同中的信息集中到同一套房源下，保留来源、原文定位和变更记录，帮助你完成信息确认、多房源比较、问题跟踪和签约前核对。

当前版本为 **1.0.0 Windows 本地个人版**：程序、数据库和上传材料都运行在你自己的电脑上，通过浏览器访问本机地址使用。智能识别为可选功能，默认关闭；不配置 API Key 也能使用全部基础功能。

- 项目主页：<https://github.com/Stella-0203/RentMate>
- 正式版本发布页：<https://github.com/Stella-0203/RentMate/releases/tag/v1.0.0>
- 问题反馈与建议：<https://github.com/Stella-0203/RentMate/issues>

> **普通用户**：请直接阅读[获取与快速安装](#获取与快速安装)；**开发者与维护者**：源码结构、本地开发与运行包构建见[开发者说明](#开发者说明)。

## 适用场景

- 同时了解多套房源，想把租金、押金、物业费、通勤、维修承诺等信息放在一起对照。
- 看过房、和房东或中介聊过之后，资料零散，容易忘记某项承诺是谁在什么时候说的。
- 收到租赁合同草稿后，希望逐项核对租金、租期、押金、维修责任等关键条款，并保留原文依据。
- 希望重要判断由自己确认，而不是让工具替你做最终决定。

RentMate 不是房源搜索平台，不提供在线找房、自动联系房东、在线签约、区域推荐或法律效力判断，也不替代你的实地看房和正式合同审查。

## 核心功能

| 功能 | 说明 |
|---|---|
| 租房计划与需求 | 创建计划，管理预算、硬性条件和偏好；记录需求状态和房源数量 |
| 房源管理 | 在一个计划下管理多套房源，记录基本信息和跟进状态 |
| 材料上传与档案 | 上传 PDF、Word、文本、图片或粘贴文本；查看解析状态，手动或经确认后形成房源档案 |
| 智能识别（可选） | 经你逐任务确认后，协助提取材料信息、整理看房观察、整理沟通承诺和摘录合同条款；结果始终是先待确认的候选内容 |
| 看房记录 | 记录看房时间、参与人、现场观察和检查清单，可追加观察 |
| 沟通记录 | 按时间记录与房东、中介的沟通，保留每次版本及房东承诺 |
| 问题跟踪 | 把疑问、承诺或风险建立为问题，持续添加处理日志并标记解决状态 |
| 合同核对 | 对租赁合同固定十项内容逐项核对，查看原文依据、处理差异并关联档案 |
| 多房源比较 | 创建比较方案，按默认或自定义维度并排查看多个房源，保存不可变比较快照 |
| 本地数据管理 | 个人数据、上传原件和数据库保存在本机，正常停止服务后继续保留 |

## 运行环境

普通用户只需准备以下两项，**不需要**安装 Node.js、npm、Vite、独立 PostgreSQL、Git 或 IDE：

- **Windows 10 / 11（64 位）**，建议保持系统更新。具体受支持的 Windows 版本以 Docker Desktop 官方页面为准。
- **Python 3.12（64 位，x64）**，安装时建议勾选 `Add python.exe to PATH` 与 `tcl/tk and IDLE`（Tcl/Tk 仅 ConfigureAI 图形配置工具需要；未安装时基础业务功能仍可继续使用）。
- **Docker Desktop for Windows**，使用 Linux 容器模式；按官方要求启用 WSL 2 与硬件虚拟化，安装后先启动并等待其显示运行中。

官方下载与要求页面：

- Python Windows 下载：<https://www.python.org/downloads/windows/>（3.12 系列页面：<https://www.python.org/downloads/release/python-31210/>）
- Docker Desktop 下载：<https://www.docker.com/products/docker-desktop/>
- Docker Desktop Windows 安装说明：<https://docs.docker.com/desktop/setup/install/windows-install/>

首次安装需要联网访问 Python 包源（PyPI）和 Docker Hub。运行期间只需要本机浏览器；智能识别任务还需要能访问 DeepSeek 模型服务。

## 获取与快速安装

正式 Windows 运行包文件名为 `RentMate-1.0.0-Windows-x64.zip`，同一发布页面同时提供校验文件 `RentMate-1.0.0-Windows-x64.zip.sha256`。请从 GitHub Release 页面下载：<https://github.com/Stella-0203/RentMate/releases/tag/v1.0.0>；如该页面尚未提供 `v1.0.0`，说明正式发布尚未完成，请以仓库 Releases 页面的最新正式版本为准。普通用户只需下载上述 ZIP，**不需要**下载 GitHub 自动生成的 “Source code” 压缩包。

ZIP 解压后根目录包含五个入口脚本和用户文档。如果你拿到的是源码仓库，请按下方“开发者说明”构建或运行，不要把源码目录直接当作普通用户运行包。

1. 将 `RentMate-1.0.0-Windows-x64.zip` **完整解压**到普通用户可写的文件夹，例如 `D:\RentMate-1.0.0`，支持中文和空格路径。不要在压缩包内直接运行脚本。
2. 双击 `Install.bat`。脚本会检查 Python 和 Docker，创建 `%LOCALAPPDATA%\RentMate` 个人数据目录与独立数据库，安装运行依赖并完成数据库初始化。首次安装需要等待数分钟。
3. 看到“安装完成”后双击 `Start.bat`。窗口会显示本次访问地址（首选 `http://127.0.0.1:8000`；端口被占用时会自动选择其他空闲端口）。
4. 用浏览器打开窗口显示的地址，在“登录与注册”页面注册账号并登录。首次注册的账号是普通用户；本版本不预置默认账号或管理员。
5. 按[用户使用手册](docs/用户使用手册.md)创建计划并开始使用。遇到异常时双击 `Check.bat` 查看诊断结果；下载后可核对发布页公布的 SHA-256（例如 `certutil -hashfile RentMate-1.0.0-Windows-x64.zip SHA256`）。

详细准备、安装检查、重复安装和目录迁移见[Windows 安装指南](docs/Windows安装指南.md)。

## 日常启动与停止

| 入口 | 用途 |
|---|---|
| `Install.bat` | 首次安装；补装缺失依赖；在目录迁移或重复安装后核对并修复运行环境，不覆盖已有个人数据 |
| `Start.bat` | 启动个人数据库、应用服务和后台 Worker，检查健康状态后显示访问地址并尝试打开浏览器 |
| `Stop.bat` | 正常停止受管的应用服务、Worker 和数据库，保留个人数据、上传文件与配置 |
| `Check.bat` | 只读诊断：检查 Python、Docker、数据库、应用服务、Worker、日志和智能识别状态，不打印密钥 |
| `ConfigureAI.bat` | 打开“RentMate · 智能识别设置”窗口，配置可选择使用的智能识别 |

日常使用只需记住：**使用前 `Start.bat`，使用后 `Stop.bat`，异常时 `Check.bat`**。即使没有执行 `Stop.bat` 就直接关机，下次 `Start.bat` 也会检查并恢复受管服务；但建议正常停止，避免正在写入的数据中断。

## 可选智能识别

智能识别默认**未配置且关闭**。未配置时，上传、解析、档案确认、看房、沟通、问题跟踪、合同人工核对和比较等基础功能仍可正常使用。

启用智能识别需要同时满足：

1. 在 `ConfigureAI.bat` 中填写并保存 DeepSeek API Key；
2. 用网页右上角账号菜单的“智能识别绑定”生成一次性绑定码，在 `ConfigureAI.bat` 中绑定一个普通用户账号；
3. 在具体业务页面针对某个任务阅读提示并点击确认授权。

模型输出只是待确认的信息项、待处理条目或合同摘录，不会自动写入已确认档案，也不会作出法律效力判断。每次模型请求可能产生外部 API 费用，由你的 DeepSeek 账号自行承担。配置步骤、隐私范围和常见错误见[智能识别配置指南](docs/智能识别配置指南.md)。

## 文档导航

| 文档 | 适合谁 | 内容 |
|---|---|---|
| [请先阅读.txt](请先阅读.txt) | 首次使用 | 一页纸了解安装、启动、停止和求助入口 |
| [Windows 安装指南](docs/Windows安装指南.md) | 首次安装、重装或迁移 | 系统准备、Python/Docker 安装要点、`Install.bat` 流程、成功判断与常见失败 |
| [用户使用手册](docs/用户使用手册.md) | 所有使用者 | 从注册到比较、合同核对的逐步操作说明 |
| [智能识别配置指南](docs/智能识别配置指南.md) | 需要智能识别的人 | DeepSeek Key、账号绑定、逐任务授权、费用与隐私 |
| [常见问题及故障排查](docs/常见问题及故障排查.md) | 遇到报错的人 | `Check.bat` 解读、安装/启动/登录/解析/识别问题排查 |
| [数据管理与安全说明](docs/数据管理与安全说明.md) | 关心数据的人 | 数据存放位置、加密方式、删除与卸载边界、备份现状 |
| [CHANGELOG.md](CHANGELOG.md) | 想了解版本变化的人 | 1.0.0 与历史版本的主要变更 |

## 数据存储与隐私

- 个人数据默认保存在 `%LOCALAPPDATA%\RentMate`，包括配置、上传原件、日志、运行状态和智能识别凭据；运行包解压目录本身不保存用户数据。
- 房源、档案、看房、沟通、问题、合同核对和比较快照保存在本机 PostgreSQL 16 Docker 数据卷 `rentmate-personal-pgdata` 中；上传原件保存在个人目录的 `uploads` 子目录。
- 应用默认只监听 `127.0.0.1`，不接受其他电脑直接访问；数据库端口也只绑定本机回环地址。
- 智能识别 API Key 使用 Windows 当前用户 DPAPI 加密保存在个人目录 `secrets` 子目录，其他 Windows 账户无法直接解密；网页不会显示或保存 API Key。
- 只有你在具体任务上明确授权后，相关材料片段、沟通内容、看房观察或合同文本才会发送给 DeepSeek 模型服务；不会发送账号密码、Cookie、数据库连接信息或 API Key。
- 正常执行 `Stop.bat` 不会删除数据。卸载运行包、删除个人数据目录和删除 Docker 数据卷是不同操作，详见[数据管理与安全说明](docs/数据管理与安全说明.md)。
- 数据备份与恢复采用经实机验证的手动流程（数据库 `pg_dump`/`pg_restore` + `uploads` 复制），入口与限制见[数据管理与安全说明](docs/数据管理与安全说明.md)第七节；当前版本没有内置一键备份/恢复界面。

## 兼容性验证范围

RentMate 1.0.0 已在 Windows 本机隔离环境完成安装、核心业务流程、数据持久化、备份恢复及真实模型调用验证。受当前验证条件限制，以下场景**尚未完成**端到端验证：

- 多台独立 Windows 设备的兼容性验证；
- 全新 Windows 环境首次安装复现；
- 本机没有 PostgreSQL Docker 镜像缓存时的完整首次下载验证；
- 跨版本数据库备份恢复；
- 跨机器或重装系统后的 DPAPI 密钥迁移。

不同设备的 Docker Desktop、WSL、系统权限、网络及虚拟化配置可能存在差异，可能影响首次安装。安装或使用中遇到问题，欢迎通过 [GitHub Issues](https://github.com/Stella-0203/RentMate/issues) 反馈，并附上 `Check.bat` 输出与相关日志（请勿包含 API Key、数据库密码或其他敏感信息）。

## 已知限制

- 本版本是单机个人版，仅供本机一个普通用户使用智能识别；不支持多用户远程协作部署、域名/HTTPS 公网发布或生产集群编排。
- 图片材料（PNG/JPEG）只保存原件，不解析、不提取、不发起智能识别；需要核对文本时请上传可解析的 PDF、Word、文本或粘贴文字。
- 智能识别不会自动执行：创建任务、保存 API Key、启动 Worker 都不会触发模型调用；未授权或授权已失效的任务保持等待状态。
- 智能识别结果可能不完整或有误，必须由你确认、修改或排除；合同核对结果不构成法律意见，也不判断合同是否可安全签署。
- 合同核对仅覆盖固定的十项核对内容；合同条款与档案的自动关联只在编码完全一致且候选唯一时发生，其他情况需要手动关联。
- 比较功能不提供绝对评分、权重、排名或唯一推荐，也不会生成异步摘要报告。
- 不提供在线房源搜索、网页抓取、自动联系房东、在线签约、区域分析推荐、复杂报表导出或对公业务管理。
- 当前版本不提供内置一键备份/恢复界面，`backups` 目录仅作预留；已提供经实机验证的手动备份/恢复流程（数据库 `pg_dump`/`pg_restore` + `uploads` 复制），详见[数据管理与安全说明](docs/数据管理与安全说明.md)第七节。备份包含个人业务数据但不含数据库密码、API Key 与 DPAPI 密钥，仅支持恢复到同一版本的全新空白环境。
- 运行包不包含管理员管理后台的写操作、任务取消/重试/删除、用户管理或审计日志页面；页面右上角“后台概览”仅供管理员查看只读统计与任务摘要。

## 开发者说明

以下内容面向维护源码或构建运行包的人员；普通用户不需要执行本节命令，也不需要安装 Node.js 或开发工具。

### 技术栈与目录

- 后端：Python 3.12、FastAPI、Pydantic v2、SQLAlchemy 2、Alembic、PostgreSQL 16、psycopg、pypdf、python-docx；独立 Python Worker 轮询 PostgreSQL 任务表。
- 前端：Vue 3、TypeScript、Vite、Pinia、Vue Router、Element Plus、Vitest。
- 主要目录：

```text
backend/       FastAPI API、受控 Worker、Alembic 迁移、后端脚本与测试
frontend/      Vue 3 前端源码与生产构建产物 dist/
ops/           本地 PostgreSQL Docker Compose 与角色初始化脚本
scripts/       个人运行环境编排、AI 配置工具与运行包构建
docs/          正式用户文档
mock/          前端开发与单测使用的 Mock 数据
data/          本地临时与运行期数据（不提交、不进入运行包）
```

源码仓库与 Windows 运行包内容不同：运行包只包含运行所需的后端代码、迁移、依赖锁定文件、预构建前端 `frontend/dist`、个人运行脚本和正式用户文档；不包含测试、开发依赖锁定文件、源码仓库隐藏目录、`.env`、个人配置、日志、上传文件和内部评审资料。

### 版本与契约

- 产品版本：`1.0.0`，唯一版本源为仓库根目录 `VERSION`；后端 `backend/pyproject.toml`、应用版本声明、前端 `package.json` 与 `package-lock.json` 保持一致。
- API 契约：v1（OpenAPI 路径 `/api/v1`）；数据库迁移头：`0018_ai_task_authorization`，共 30 张业务表加 `alembic_version`；Agent 提示词版本：`agent4.6`，独立于产品版本管理。

### 源码本地开发

本地开发环境已在本机验证过 Python 3.12.10、Node.js 22、npm 10 与 Docker 的 PostgreSQL 16 镜像；需自行准备开发数据库与 `.env`，不要提交或把开发配置打进运行包。

```powershell
# 开发数据库（示例）
docker compose -f ops/docker-compose.yml up -d

# 后端
cd backend
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
alembic upgrade head
uvicorn app.main:app --host 127.0.0.1 --port 8000

# 前端（新终端）
cd frontend
npm ci
npm run dev
```

- 开发模式前端默认使用 Mock 数据；连接真实后端时在仓库根目录 `.env` 设置 `VITE_USE_MOCK=false`，并让后端 `ALLOWED_ORIGINS` 包含开发地址。
- 正式同源入口为 `python -m app.production --env-file <显式配置文件>`，不读取仓库根 `.env`；它只提供预构建前端与 API，不自动执行迁移、不启动 Worker、默认不调用模型。
- 生产构建：`cd frontend && npm ci && npm run build` 生成 `frontend/dist`；运行包只需携带构建产物，普通用户运行时不需要 Node.js。
- 后端测试必须从 `backend/` 目录执行：`.\.venv\Scripts\python.exe -m pytest tests -q -p no:cacheprovider`。测试默认连接独立测试库并校验库名，禁止指向开发库、演示库或个人运行数据库。
- 前端测试：`cd frontend && npm run test` 与 `.\node_modules\.bin\vue-tsc --noEmit`。

### 构建 Windows 运行包

构建前先准备 `frontend/dist`（`cd frontend && npm ci && npm run build`），然后在仓库根目录执行正式发布包构建：

```powershell
python scripts/personal/build_candidate.py --release --formal-release --verify-reproducible --output data/release-v1.0.0 --dist frontend/dist
```

- 正式发布包必须显式传入 `--formal-release`，包内 `release-info.json` 的 `release_status` 为 `formal-release`，并记录产品名称、产品版本、目标平台、源码提交 SHA、API 契约版本、数据库迁移版本与 Prompt 版本。
- 省略 `--formal-release` 仍可构建原候选包（`release_status` 为 `delivery-candidate-unreleased`）；仅使用 `--output <空目录> --dist frontend/dist` 可构建向后兼容的候选运行目录。候选包不会被误标记为正式发布版本。
- 输出目录必须不存在或为空，以免覆盖已有产物。构建脚本按白名单收集文件，生成确定性 ZIP、`.sha256`、包内 `release-info.json` 与 `release-manifest.json`，并校验版本、迁移头、提示词版本、静态资源和敏感信息。
- 构建前请确保工作区干净并使用标准 Windows 检出（仓库 `.gitattributes` 已固定 `.bat`/`.cmd`/`.ps1` 为 CRLF）；从准确提交构建正式包后，核对 `release-info.json` 的 `source_git_commit` 与发布提交一致。
- 构建仅需 Python 运行环境；发布前需按交付流程另行完成冻结环境安装、浏览器全流程与备份恢复验收，本说明不替代发布检查单。

## 版本变更记录

完整变更见 [CHANGELOG.md](CHANGELOG.md)。`1.0.0` 条目记录 Windows 个人运行环境、正式用户文档、受控智能识别与逐任务授权、合同核对、问题跟踪和多房源比较等能力；历史 `v0.1.0` 为阶段成果源码发布，不包含本版 Windows 一键运行包。