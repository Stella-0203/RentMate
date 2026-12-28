# RentMate 1.0.0 Windows 安装指南

本指南面向第一次在 Windows 电脑上安装 RentMate 的普通用户。按顺序完成系统准备、首次安装、启动和注册即可开始使用。安装过程不需要编程基础，也不需要另外安装 Node.js、npm、Vite、独立 PostgreSQL、Git 或 IDE。

## 一、安装前需要准备什么

### 1. 系统与软件要求

| 项目 | 要求 | 说明 |
|---|---|---|
| 操作系统 | 64 位 Windows 10 或 Windows 11 | 建议保持系统更新；具体受支持版本以 Docker Desktop 官方页面为准 |
| 处理器与内存 | 支持硬件虚拟化的 64 位处理器，建议至少 8 GB 内存 | 数据库运行在 Docker 容器中，需要一定内存余量 |
| Python | Python 3.12（64 位 x64） | 已在 Python 3.12.10 环境验证；建议安装时勾选 Tcl/Tk 和 IDLE（ConfigureAI 需要 Tkinter；基础业务功能可在未安装 Tkinter 时继续使用） |
| Docker | Docker Desktop for Windows，使用 Linux 容器 | 需要启用 WSL 2 和硬件虚拟化；安装后必须保持运行 |
| 磁盘空间 | 建议至少预留 5 GB 可用空间 | 用于程序、Python 依赖、数据库镜像和个人数据 |
| 网络 | 安装时需联网 | 访问 PyPI 下载 Python 依赖、访问 Docker Hub 下载 PostgreSQL 镜像；使用智能识别时还需访问 DeepSeek 服务 |
| 浏览器 | 新版 Edge、Chrome 或 Firefox | 用于访问本机 RentMate 页面 |

官方下载与说明页面（请以页面当前内容为准）：

- Python Windows 下载页：<https://www.python.org/downloads/windows/>
- Python 3.12.10 发布页：<https://www.python.org/downloads/release/python-31210/>
- Docker Desktop 下载页：<https://www.docker.com/products/docker-desktop/>
- Docker Desktop Windows 安装说明：<https://docs.docker.com/desktop/setup/install/windows-install/>

### 2. 安装 Python 3.12（64 位）

1. 打开 <https://www.python.org/downloads/windows/>，在 Python 3.12 系列中找到 **Windows installer (64-bit)** 并下载。
2. 双击安装包。在第一个安装界面底部，务必勾选 **Add python.exe to PATH**。
3. 点击 **Customize installation**，建议勾选 **tcl/tk and IDLE**（仅 ConfigureAI 智能识别设置窗口需要 Tkinter/Tcl；未勾选时基础业务功能仍可正常使用），其余保持默认，继续并完成安装。
4. 可选验证：按 `Win + R` 输入 `cmd` 回车，在命令窗口执行：

```text
py -3.12 --version
```

应显示 `Python 3.12.x`。如果提示找不到命令，重新打开命令窗口，或检查安装时是否勾选了 PATH。

> 说明：`Install.bat` 会依次查找 `py -3.12`、`python` 以及常见安装目录，并校验版本必须为 3.12 且为 64 位。即使没有配置 `python` 命令，只要安装在常规目录也可能被自动找到；找不到时窗口会给出中文提示。

### 3. 安装并启动 Docker Desktop

1. 打开 <https://www.docker.com/products/docker-desktop/> 下载 Windows 版本安装包。
2. 按 Docker 官方安装说明完成安装。安装过程中若提示启用 WSL 2 或重启电脑，请按提示操作。
3. 如果电脑尚未启用虚拟化，需要进入 BIOS/UEFI 开启硬件虚拟化，或按 Docker 官方说明启用 Windows 虚拟化功能。修改 BIOS 前请先确认电脑厂商的说明。
4. 安装完成后从开始菜单启动 **Docker Desktop**。等待右下角图标和主界面显示运行中（Running / Engine running）。
5. 可选验证：在命令窗口执行 `docker version`，能看到 Client 和 Server 信息即表示 Docker 正在运行。

> 注意：仅安装 Docker Desktop 不够，必须让它处于运行状态后再执行安装或启动脚本。RentMate 使用 Linux 容器运行 PostgreSQL，不需要你理解或手动创建数据库。

### 4. 准备并解压运行包

1. 取得 `RentMate-1.0.0-Windows-x64.zip`。
2. 右键 ZIP 文件，选择“全部解压缩”，解压到普通用户可写的位置，例如 `D:\RentMate-1.0.0` 或桌面上的文件夹。
3. 路径可以包含中文和空格，但请避免解压到 `C:\Program Files` 等需要管理员权限的目录。
4. 不要直接在压缩包预览窗口中双击 BAT 文件；必须先完整解压。

解压后的根目录应能看到 `Install.bat`、`Start.bat`、`Stop.bat`、`Check.bat`、`ConfigureAI.bat`、`请先阅读.txt`、`README.md`、`CHANGELOG.md`、`VERSION`、`docs`、`backend`、`ops`、`scripts`、`frontend` 等文件或文件夹。

## 二、首次安装

### 安装步骤

1. 确认 Docker Desktop 已经启动并处于运行中状态。
2. 打开解压后的 RentMate 文件夹，双击 **`Install.bat`**。若 Windows 弹出安全确认，请确认运行来源是你刚刚解压的文件。
3. 安装窗口保持打开，等待脚本依次完成检查与安装。首次安装通常需要数分钟，主要步骤包括：
   - 检查 Python 3.12 为 64 位，并检查 Docker 可用；
   - 在 `%LOCALAPPDATA%\RentMate` 创建个人数据目录；
   - 在个人目录中创建独立的 Python 虚拟环境，并从 PyPI 安装锁定版本的运行依赖；
   - 向 Docker Hub 拉取或复用 PostgreSQL 16 镜像；
   - 创建本机个人数据库容器并初始化最小权限应用角色与迁移角色；
   - 执行数据库迁移，初始化全部表结构；
   - 生成个人运行配置和随机数据库密码，并校验安装结果。
4. 等待窗口中出现 **“安装完成”**。若中途出现红色失败信息或退出，请保持窗口内容，按[常见问题及故障排查](常见问题及故障排查.md)或运行 `Check.bat` 查看原因。

### 安装过程中会自动创建什么

| 位置或对象 | 内容 |
|---|---|
| `%LOCALAPPDATA%\RentMate` | 个人数据总目录；可用环境变量 `RENTMATE_HOME` 指定其他位置 |
| `%LOCALAPPDATA%\RentMate\config` | 个人运行配置、Compose 配置、安装元数据和智能识别非敏感配置 |
| `%LOCALAPPDATA%\RentMate\secrets` | 智能识别密钥等由 Windows 当前用户 DPAPI 加密的文件 |
| `%LOCALAPPDATA%\RentMate\uploads` | 你上传的材料原件 |
| `%LOCALAPPDATA%\RentMate\logs` | 安装、应用和 Worker 日志 |
| `%LOCALAPPDATA%\RentMate\runtime` | 虚拟环境、端口与进程状态、Worker 心跳和运行配置 |
| `%LOCALAPPDATA%\RentMate\temp`、`backups` | 临时目录和手动备份预留目录（不会自动写入备份） |
| Docker 容器 `rentmate-personal-db` | 个人 PostgreSQL 16 数据库，仅监听 `127.0.0.1:55432` |
| Docker 数据卷 `rentmate-personal-pgdata` | 数据库实际数据文件 |

> 请勿手动编辑 `config` 或 `secrets` 中的文件，也不要删除 Docker 数据卷。安装脚本会自动生成随机数据库密码；这些信息只保存在你的个人目录中，不会写入运行包目录。

### 如何判断安装成功

满足以下任意一项即可继续：

- `Install.bat` 窗口明确显示“安装完成”。
- 双击 `Check.bat`，检查结果中的 Python、Docker、数据库、安装状态、应用服务分区没有阻断性失败；应用服务尚未启动时会提示未运行，这是正常现象，继续执行 `Start.bat` 即可。
- 执行 `Start.bat` 后窗口显示访问地址，并能用浏览器打开登录页。

如果 `Install.bat` 提示缺少 Python、Docker 未启动、依赖下载失败或数据库初始化失败，请先解决对应问题再重新运行 `Install.bat`。重复运行是安全的，不会清空已有计划、材料或账号。

## 三、首次启动与注册

1. 双击 **`Start.bat`**。
2. 脚本会依次启动个人数据库、正式应用服务和后台 Worker，并通过健康检查确认应用可用。
3. 启动成功后，窗口会打印访问地址，通常为 `http://127.0.0.1:8000`，并尝试自动打开默认浏览器。若 8000 端口已被其他程序占用，RentMate 会自动选择其他空闲端口；**请始终以本次窗口显示的地址为准**。
4. 在浏览器中打开该地址，进入“登录与注册”页面，切换到注册，填写显示名称、邮箱和密码完成注册，然后登录。
5. 本版本不预置默认账号、演示账号或管理员账号。注册后的账号为普通用户；管理员账号只在开发或运维场景由受控脚本创建，普通安装不需要使用。

启动后若页面显示“暂时无法连接”，可等待数秒后刷新；仍无法访问时，请查看 `Start.bat` 窗口提示并运行 `Check.bat`。

## 四、日常使用与停止

- **每次使用**：确认 Docker Desktop 正在运行，双击 `Start.bat`，按窗口显示地址打开页面。
- **使用结束**：关闭浏览器页面后，双击 `Stop.bat`。脚本会正常停止应用、Worker 和数据库容器，不会删除个人数据、上传材料、账号或智能识别设置。
- **下次使用**：再次双击 `Start.bat`，原有数据仍在。
- **不要直接关闭黑色窗口**：安装、启动、停止过程中关闭命令窗口可能导致步骤中断；请等待出现完成提示后再关闭。
- 如果只是重新打开浏览器而服务仍在运行，直接访问上次地址即可，不需要重复启动。

## 五、重复安装、升级与目录迁移

### 重复运行 Install.bat

如果误关安装窗口、补装依赖或需要核对环境，可以再次双击 `Install.bat`。脚本是幂等的：不会覆盖已有配置、密钥、数据库密码或用户数据，也不会重新创建数据库。请先确认 Docker Desktop 正在运行。

### 更换运行包目录或升级到新版本运行包

1. 先双击旧目录中的 `Stop.bat`，等待停止完成。
2. 将新的运行包完整解压到一个**新的空目录**，不要覆盖正在使用的旧目录，也不要覆盖 `%LOCALAPPDATA%\RentMate`。
3. 双击新目录中的 `Install.bat`，让脚本核对 Python、依赖、数据库和路径；已存在的个人数据目录和数据库会被保留。
4. 双击新目录中的 `Start.bat`，确认数据和账号仍可访问。
5. 确认新目录可用后，旧运行包文件夹可以按普通文件处理；但**不要删除 `%LOCALAPPDATA%\RentMate`、Docker 数据卷或智能识别密钥**，它们仍被新目录使用。

如果只是把整个运行包文件夹移动到另一个位置，启动脚本会检测运行包目录变化，并在校验通过后安全更新路径元数据；为稳妥起见，仍建议先停止服务再移动。不要手动修改 `config\personal.env` 或 `config\compose.env` 中的路径和数据库身份。

### 备份与恢复（经实机验证）

- 备份/恢复为**手动 PowerShell 流程**，已在全新独立目标环境验证数据库逻辑备份、`uploads` 原件、账号登录与业务数据一致性；完整命令、版本要求与限制见[数据管理与安全说明](数据管理与安全说明.md)第七节。
- 要点：先 `Stop.bat` 停止应用与 Worker，备份脚本使用唯一时间戳目录并检查每条外部命令退出状态，用 `pg_isready` 轮询数据库真正就绪后才执行 `pg_dump` 导出数据库并复制 `uploads`（失败立即终止并清理不完整目录）。
- 恢复前在**全新空白环境**完成 `Install.bat`；恢复脚本会校验备份元数据/哈希、目标安装身份、应用已停止、数据库空白（全部业务表 0 行）与上传目录为空，任一不满足即安全拒绝。数据库使用 `pg_restore --clean --if-exists --exit-on-error --single-transaction` 单事务恢复，失败回滚且不继续后续步骤；成功后清除 `user_sessions`、复制 `uploads` 并逐个校验哈希。
- 数据库恢复与上传文件复制属于不同持久化操作，不是跨文件系统原子事务；若数据库成功但文件复制失败，请勿启动，丢弃该目标环境并从备份重新恢复到全新空白环境。备份包含个人业务数据但不包含数据库密码、API Key 与 DPAPI 密钥；恢复后需重新配置智能识别并重新绑定账号。

## 六、卸载运行包和清除个人数据

| 操作 | 结果 |
|---|---|
| 删除解压后的运行包文件夹 | 只删除程序文件；个人数据、数据库和上传材料仍保留在个人目录与 Docker 卷中 |
| 删除 `%LOCALAPPDATA%\RentMate` | 会删除配置、上传原件、日志和智能识别凭据，**可能造成数据无法恢复** |
| 删除 Docker 数据卷 `rentmate-personal-pgdata` | 会删除数据库中的计划、房源、档案、问题、核对与比较数据，**无法恢复** |

当前正式版没有“一键卸载并清除所有数据”的入口。不要为了“卸载干净”而自行删除个人目录或数据卷；如需清理或迁移数据，请先阅读[数据管理与安全说明](数据管理与安全说明.md)。

## 七、常见失败速查

| 现象 | 常见原因 | 处理方向 |
|---|---|---|
| 窗口提示未找到 Python 或版本不匹配 | 未安装 Python、安装的是 32 位或非 3.12 版本 | 安装 Python 3.12 x64，勾选 PATH 后重新运行 `Install.bat` |
| `ConfigureAI.bat` 提示缺少 Tkinter/Tcl | 安装 Python 时未勾选 `tcl/tk and IDLE` | 重新运行 Python 安装包选择 Modify 勾选该组件；基础功能不受影响 |
| 提示 Docker 不可用或未启动 | Docker Desktop 未安装或未运行 | 启动 Docker Desktop，等待 Running 后重试 |
| 依赖下载失败 | 无法访问 PyPI 或网络不稳定 | 检查网络、代理或稍后重试；已下载部分会复用 |
| PostgreSQL 镜像下载失败 | 无法访问 Docker Hub 或镜像拉取中断 | 检查 Docker Desktop 网络，稍后重新运行 `Install.bat` |
| 数据库初始化或迁移失败 | 数据卷状态异常、端口占用或上次安装中断 | 运行 `Check.bat`，查看提示与日志；不要自行删除数据卷 |
| 启动后浏览器无法打开 | 端口不是 8000、浏览器未自动打开或服务仍在启动 | 以 `Start.bat` 窗口显示地址为准，手动复制到浏览器 |
| 安装或启动时提示已有实例运行 | 上次启动的进程或 Worker 未正常停止 | 先运行 `Stop.bat`，再查看 `Check.bat` 提示 |

更完整的现象、原因、步骤和恢复确认见[常见问题及故障排查](常见问题及故障排查.md)。