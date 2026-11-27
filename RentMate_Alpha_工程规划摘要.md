# RentMate_Alpha_工程规划摘要

> **快照材料（2026-11-26 15:29）。** 其中的 JWT／`JWT_SECRET`、MSW、云服务器部署等表述，已被 A2（单会话令牌）、A4（统一 API Client Mock）与同日部署决策（本地局域网）取代；工作量数字亦已被后续核算更新。不作为开发依据。

**用途**：供项目负责人与 ChatGPT 讨论部署选型、模块划分、工作量平衡与 14 天冲刺安排。
**依据**：冻结基线（总纲 V1.2＋D-103～D-105、需求 V1.2、阶段一～六、页面清单 33 页/ P0 21＋F02、启动计划含 §11）及《前端/后端模块划分》《接口与集成依赖表》《工程基础设施与前置条件》《14 天任务表》。
**说明**：仅提取已有报告结论；未确定项标「待确认」；不重新推荐云厂商、不调整架构。

---

## 1. 工程总体架构

| 层 | 已确定技术 | 依据 |
|---|---|---|
| 前端 | Vue 3＋TypeScript＋Vite＋Pinia＋Vue Router＋Element Plus（响应式 Web，375px 最低验收） | 阶段二 §8.3、§8.5 |
| 后端 | Python 3.12＋FastAPI＋Pydantic v2＋Uvicorn；SQLAlchemy 2.0＋Alembic | 阶段二 §8.3 |
| 数据库 | PostgreSQL 16（默认；17/18 为候选，**待确认**），JSONB 快照＋`FOR UPDATE SKIP LOCKED` 任务队列 | 阶段二 §8.3、阶段六 §12.2-3 |
| Agent | Pydantic AI v2（锁小版本）＋OpenAI 兼容 API；单轮结构化输出，**P0 不使用工具调用**；`LlmPort` 端口＋`AgentGateway` 适配器 | 阶段三 §5.0、阶段六 §5.1 |
| 文件 | 本地卷 `uploads/` ＋鉴权下载接口；`StoragePort` 端口，S3 实现预留不实现；`storage_key` 存相对键 | 阶段六 §6 |
| 异步 | PostgreSQL `agent_jobs` 表＋独立 Worker 进程（同镜像不同 command），租约 5 分钟＋三键幂等；**不引入 Redis/Celery** | 阶段二 §6.5、阶段六 §5.3 |
| 部署形态 | 单机 Docker Compose：caddy / api / worker / db / backup；Caddy 自动 TLS | 阶段六 §9.1 |

**模块关系**：模块化单体，12 业务模块＋`shared`。依赖方向单向：`identity → planning → property → archive`；`extraction` 依赖 `archive/viewing/communication/issue`；`verification` 依赖 `archive/extraction`；`comparison` 依赖 `planning/property/archive/issue`；`agent` 不被业务模块依赖（经 `LlmPort` 倒置）；`admin` 依赖 `identity`＋`agent`。

**架构红线**（已冻结）：Agent 无数据库写权限，只产出候选；用户确认（L4）与正式写入（L5）是独立同步事务；业务状态／任务状态／LLM 上下文三分。

---

## 2. 前端模块划分

13 个模块（`FE-0` 基座＋12 业务）。工作量按「1 人日＝6 有效小时」估算。

| 模块 | 包含页面/功能 | 核心工作 | 后端依赖 | 工作量(人日) | 难度 |
|---|---|---|---|---|---|
| FE-0 基座 | 应用壳、路由守卫、请求层、Pinia、主题 token、375px、`useJobPolling` | 分层目录、axios 封装、错误映射、轮询 composable | 无（Mock） | 1.5 | 中 |
| FE-1 认证账户 | F01 登录、F02 注册、F03 隐私、全局页头 | 表单校验、注册开关、会话失效跳转 | `/auth/*` | 1.0 | 低 |
| FE-2 计划需求 | F04/F05/F06/F08 | 列表/卡片、硬性 vs 偏好、暂搁区隔 | `/plans*`、`/requirements*` | 1.0 | 低 |
| FE-3 房源与档案 | F07/F11/F12/F15/F16 | 四分区、徽标、分组不折叠、抽屉三跳 | `/properties*`、`/items*` | 1.8 | 中高 |
| FE-4 材料与提取 | F17/F18/F19＋任务态 | 上传校验、状态四态、删除影响 | `/materials*`、`/jobs/{id}` | 1.0 | 中 |
| FE-5 候选与差异 | F13/F14 | 逐条处置、修改后确认分栏、split 条件输入 | `/items`、`/differences` | 1.5 | 中高 |
| FE-6 待复核(D-104) | F12 内嵌处置面板 | 原值/基线/来源前后并列、四按钮 | `POST /items/{iid}/recheck` | 0.5 | 中 |
| FE-7 看房 | F20（并入 F21）/F21 | 清单勾选、拍照、三处置 | `/viewings*`、`/claims` | 1.0 | 中 |
| FE-8 沟通承诺 | F22/F23 | 版本只读、五档处置、单方陈述标注 | `/communications*`、`/claims` | 1.5 | 中 |
| FE-9 问题 | F26/F27（合并） | 三态分列与流转 | `/issues*` | 1.0 | 低 |
| FE-10 比较 | F09/F10 | 维度增删排序、矩阵/卡片同源 | `/comparisons*` | 2.0 | 高 |
| FE-11 合同核对 | F25（含 F24 发起并入） | 窄屏分组列表、三值对照、手填摘录 | `/verifications*` | 1.8 | 中高 |
| FE-12 后台 P0 | A01/A03/A04/A05（单壳三 Tab） | 聚合卡片、重置二次确认、任务列表 | `/admin/overview|jobs|demo/reset` | 1.0 | 低 |

**开发属性**：
- **可完全独立开发**：FE-1、FE-2、FE-9、FE-12（页面与接口语义简单）。
- **可用 Mock 先行**：除「真实文件上传/下载」与「Agent 轮询状态流转」外全部可 Mock（约 80% 前端工作）。
- **必须等后端**：FE-4 的上传与原文下载、FE-11 的十项摘录、FE-6 的四出口（需契约先冻结）。
- **耦合不宜拆**：FE-3↔FE-5（同数据源与徽标体系）、FE-10 的矩阵与卡片（同一 ResultDTO）、FE-4↔FE-7（共用 `UploadPanel`）。

---

## 3. 后端核心模块划分

14 个模块，23.5 人日。

| 模块 | 核心职责 | 核心对象/表 | 对外接口 | 主要依赖 | 工作量 | 难度 |
|---|---|---|---|---|---|---|
| BE-0 基座 | 配置/错误/日志/分页/DB 会话/安全 | — | `shared/*`、`core/*` | — | 1.0 | 中 |
| BE-1 identity | 注册登录、会话、`CurrentUser`、`Ownership`、admin | users、user_sessions、audit_logs | `/auth/*` | BE-0 | 1.5 | 中（安全边界） |
| BE-2 planning | 计划、需求、暂搁、需求快照 | rental_plans、requirements | `/plans*`、`/requirements*` | BE-1 | 0.5 | 低 |
| BE-3 property | 房源 CRUD、四态（仅用户改） | properties | `/properties*` | BE-2 | 0.5 | 低 |
| BE-4a archive-材料 | 上传/解析/存储/引用/影响/墓碑/清理入队 | materials、material_links | `/materials*` | BE-3、StoragePort | 1.5 | 中高（事务顺序） |
| BE-4b archive-信息项 | 状态机 I1–I8、确认/排除/恢复、基线、History、**待复核** | information_items、source_assertions、information_history | `/items*`、`POST /items/{iid}/recheck` | BE-4a | 2.0 | **高（状态机＋事务）** |
| BE-4c archive-差异 | 冲突开合、四出口、休眠激活、兄弟项 | difference_records 等 | `/differences/{did}/resolve` | BE-4b | 1.0 | **高（状态机）** |
| BE-4d 待复核 | D-104 四出口（服务已有，补端点） | 复用 4b 表 | `POST /items/{iid}/recheck` | BE-4b | 0.8 | 中高 |
| BE-5 viewing | 记录、清单生成、观察、整理 | viewing_records、observations | `/viewings*` | BE-3、BE-4b | 1.0 | 中 |
| BE-6 communication | 记录、版本、修改触发提取 | communication_records/versions | `/communications*` | BE-3 | 0.8 | 中 |
| BE-7 extraction | Claim 持久化、五档处置、对齐去重、资格派生 | extracted_claims（＋写 items/issues） | `/claims/{id}/dispose` | BE-4b/5/6/9 | 1.5 | **高（跨模块事务）** |
| BE-8 verification | 任务＋十项初始化、字面对照、逐项处置、D-100 资格 | verification_tasks/items | `/verifications*` | BE-4b、BE-7 | 1.5 | 中高 |
| BE-9 issue | 三态、依据、日志 | issues、issue_links/logs | `/issues*` | BE-3 | 0.5 | 低 |
| BE-10 comparison | 方案、维度、快照、stale | comparison_* 五表 | `/comparisons*` | BE-2/3/4b/9 | 1.5 | 中高（读一致） |
| BE-11 agent | Job 六态、租约、三键幂等、Worker、`LlmPort`、4 任务 | agent_jobs | `GET /jobs/{id}` | BE-0、业务回调 | 4.2 | **最高（异步＋外部依赖）** |
| BE-12 admin | 概览聚合、演示重置、任务监控 | 全表 is_demo | `/admin/*`（3 个） | BE-1、BE-11 | 1.2 | 低中 |
| BE-13 infra | 迁移四批、`init_roles.sql`、seed/reset、清理 | 全表 | `alembic`、`scripts/*` | BE-0 | 3.0 | 中 |

> BE-2/BE-3/BE-9 合计 1.5 在前表按 1.0＋0.5 计，此处为分项口径。

**必须负责人亲自掌握**：BE-4b、BE-4c、BE-7、BE-8（资格装配）、BE-11（全项目唯一技术峰值）。理由：状态机不变量（I1–I8）、跨模块事务、幂等与租约，一旦出错返工成本最高。
**具备独立交付条件**：BE-2、BE-3、BE-5、BE-6、BE-9、BE-12、BE-13（边界清晰、规则可由文档直接落码）。

---

## 4. 前后端集成关系

| 前端 | 后端 | 是否可并行 |
|---|---|---|
| FE-1 | BE-1 | 契约冻结后并行 |
| FE-2/3 | BE-2/3/4b | 可（Mock 先行） |
| FE-4 | BE-4a/11 | 上传需真实后端 |
| FE-5/6 | BE-4b/4c/4d | 需契约先冻结 |
| FE-7 | BE-5/7 | 可 |
| FE-8 | BE-6/7 | 可 |
| FE-11 | BE-8 | 十项摘录需真 LLM |
| FE-10 | BE-10 | 可 |
| FE-12 | BE-12 | 可 |

**必须优先冻结的 5 组契约**（D2 门禁）：①错误包络与 12 个错误码；②`items` 徽标与分区字段；③`claims/dispose` 五档枚举与 payload；④`recheck` 四出口 payload（D-104）；⑤`comparisons` 的 ResultDTO（单元格/徽标/stale）。

**关键路径**：`BE-4b → BE-7 → BE-8/BE-10`；前端 `FE-0 → FE-3 → FE-5`。**BE-4b＋BE-7 是全系统咽喉**（8 个子模块经此汇聚），S3 垂直切片必须以它为唯一目标。

---

## 5. 部署相关信息

### 5.1 必须满足

| 项 | 结论 | 依据 |
|---|---|---|
| 常驻后端服务 | **必须**（API 长驻） | 阶段六 §9.1 |
| 独立 Worker | **必须**（同镜像、不同 command，轮询 DB 任务） | 阶段二 §6.5、阶段六 §5.3 |
| 中间件 | **不需要 Redis/Celery/MQ**；队列由 PostgreSQL 承担 | 阶段二 §8.3「不引入」 |
| 数据库同机 | **可以且推荐**（Compose 容器＋`pgdata` 卷） | 阶段六 §9.1 |
| 文件持久化 | **必须**（uploads 卷；不可用临时容器磁盘） | 阶段六 §6 |
| 单机部署 | **可行**（2C4G 起） | 阶段六 §9.2 |
| 出站网络 | **必须**能访问 LLM API（HTTPS 出站） | 阶段六 §5.1 |
| 环境变量 | 9 个：`DATABASE_URL`、`DATABASE_URL_MIGRATOR`、`JWT_SECRET`、`LLM_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL`、`STORAGE_DIR`、`MAX_UPLOAD_MB`、`APP_ENV`；**D-105 新增 `ALLOW_REGISTER`** | 阶段六 §9.4 |
| 密钥管理 | `.env` 600 权限、不入库；禁止进 Git | 阶段六 §9.4 |
| HTTPS | Caddy 自动签发（需域名解析到该机） | 阶段二 §9.2 |

### 5.2 推荐但非必须

- 4C8G（2C4G 可跑，Postgres＋api＋worker 同机时 4G 内存偏紧）；磁盘 ≥40G（uploads＋备份）。
- 域名（无域名可用 `sslip.io` 类临时方案，仅适合验证）。
- 每日 `pg_dump`＋每周 uploads 打包；恢复演练一次。
- JSON 日志＋`request_id` 贯通；Sentry 可选。

### 5.3 Alpha 可简化

- 第二 Worker 副本（单 Worker 足够，可省略续租协程）。
- backup 定时容器（可先手工脚本）。
- staging 环境（不建）。
- S3/对象存储（不实现，保留端口）。
- 审计界面、A02 用户管理（D-103 已定不实现）。

### 5.4 地域与合规（**待确认**）

国内云＋域名需 ICP 备案（法定 20 工作日，实际 1–20 工作日）；香港/新加坡节点免备案、当天可解析。**该决策影响采购与首部署时点，属负责人决策项，本摘要不推荐具体厂商。**
架构本身**不绑定任何云厂商**：全部为 Docker Compose，唯一外部依赖是 OpenAI 兼容 LLM API。

---

## 6. 14 天冲刺任务摘要

| 阶段/日期 | 核心任务 | 主要交付物 | 前置依赖 | 工作量 | 关键验收点 |
|---|---|---|---|---|---|
| **S2 D1–D2** | 骨架＋迁移 0001＋契约 v1 | 目录与 CI、`settings`＋错误体系、`0001_core` 14 表、auth（含注册）、前端基座、`api-contract.md`＋8 fixture＋枚举文案表 | 决策冻结 | 4.5 | 空库 `upgrade head` 通过；三人 `compose up`；**契约冻结签字**；Mock 可登录渲染 F04 |
| **S3 D3–D5** | 垂直切片：登录→计划→房源→材料→提取→候选→确认 | BE-2/3/4a/4b、BE-11a/11b、FE-1/2/4/3/5（初步） | S2 | 8.0 | ≤60s 出候选且摘录可定位；确认后入档；重复确认 409；跨用户 404 |
| **S4 D6–D8** | 档案完整：差异＋待复核＋溯源＋看房＋问题 | BE-4c/4d/5/9、FE-6/7/9 | S3 | 6.5 | 四出口正确；recheck 四出口正确；三跳可溯；看房记录互不覆盖；问题三态 |
| **S5 D9–D11** | 链路 B＋比较＋后台 | BE-6/7/8/10/12、BE-11c、FE-8/11/10/12 | S4 | 10.0 | 五档处置与单方陈述标注；十行可处置；快照不可变＋stale；后台四页可用 |
| **S6 D12** | 功能冻结＋部署稳定＋回归 | 26 项等级核验表、`init_roles.sql`、备份恢复演练、全量回归 | S5＋部署前提 | 4.0 | 无 P0/P1 缺陷；公网稳定；恢复演练成功 |
| **S7 D13–D14** | 演示与交付 | seed 定稿、7 步演示脚本、测试报告、彩排 3 次 | S6 | 2.5 | 演示账号完整走通；`main` 与线上一致 |

**工作量分布**：S2 4.5｜S3 8.0｜S4 6.5｜S5 10.0｜S6 4.0｜S7 2.5｜贯穿测试与集成 6.0（含于 T-31/T-32）。
**集成联调**：D5、D8、D11 三个集成点各留半天，不排新功能。
**测试**：随模块自测（D3 起每日），D12 集中回归。
**部署**：Compose/Caddy 文件在 S2 可写；**实际上线时点取决于 R-4 决策**。
**Agent 链路顺序**：Job/Worker 骨架（D3）→ `extract_material`（D4–D5）→ `extract_commitments`／`extract_contract_items`（D9–D10）。

---

## 7. 三人团队工作量概览

**口径**：1 人日＝6 有效小时（含自测与调试）；端点组按「路由数×0.15＋规则复杂度」，页面按「页数×0.4＋交互复杂度」。

| 类别 | 人日 | 占比 | 说明 |
|---|---|---|---|
| 前端开发 | **16.6** | 33% | 13 模块、约 20 页（合并后） |
| 后端业务 | **19.3** | 38% | 不含 Agent 与 infra |
| Agent 核心 | **4.2** | 8% | BE-11a/b/c |
| 基础设施与部署 | **5.5** | 11% | 基座、迁移、seed、部署 |
| 测试与集成 | **7.0** | 14% | 贯穿＋三个集成点＋演示准备 |
| **合计** | **≈ 52.6** | 100% | 逐行相加；原报告文字汇总写 ≈47.3，**存在约 5 人日的汇总差异，以逐行为准** |

**容量对照**：14 天理论 42 人日，扣除站会/日志/Vlog 约 15% → **≈35 有效人日**。**缺口约 15–17 人日**（原报告按 47.3 估算为 8–9，修正后更大）。

**适格性标注**（不指定具体人）：
- **适合有前端经验者独立完成**：FE-0、FE-1、FE-2、FE-4、FE-7、FE-9、FE-12（边界清楚、组件可复用）；FE-10/FE-11 需负责人给规格。
- **适合 Python 基础者独立完成**：BE-2、BE-3、BE-5、BE-6、BE-9、BE-12、BE-13；测试用例与 Bug 台账。
- **必须负责人主导**：BE-4b、BE-4c、BE-7、BE-8（资格）、BE-11、契约冻结、集成点主持。
- **可拆为独立交付单元**：BE-2、BE-3、BE-5、BE-6、BE-9、BE-12、FE-1、FE-2、FE-9、FE-12。

---

## 8. 尚需项目负责人决策的问题

| # | 问题 | 为什么需要决策 | 影响工程工作 | 阻塞当前开发 |
|---|---|---|---|---|
| **Q-1** | **容量缺口如何消化**：路径 A（压缩测试深度与集成次数，压至 14 天）／路径 B（延至 16 天，或把比较三件降为 L2） | 两者都改变交付深度或工期，属范围决策 | T-31/T-32 深度、T-25/26 范围、D12 验收口径 | **是**（影响 S5 起排期，D6 前需定） |
| **Q-2** | **部署平台、地域与首部署时点** | 备案 1–20 工作日 vs 境外免备案；无日期则 T-33 无法排 | T-33、S6 公网验收、D12 冻结条件 | 部分（S2 可先写 Compose，实际部署阻塞 S6） |
| **Q-3** | **F-02 需求维度/单位/重要程度词表**（实现层） | 总纲 §10.2 授权细化，需求 §9.2-3 未定；不定则前后端各自造 | BE-2 校验、FE-2 控件、比较维度映射 | 是（D2 前需定稿） |
| **Q-4** | **是否启用 D8 前端砍点阈值**（D8 完成不足 8 个前端模块时，FE-10 降为仅桌面矩阵） | 属预先约定的止损规则，需负责人授权 | FE-10 范围、D9–D11 排期 | 否（D8 才触发） |
| **Q-5** | **PostgreSQL 大版本**（16 默认／17／18） | 阶段二 §10.3-5、阶段六 §12.2-3 仍列待确认 | 镜像与驱动、部署 | 否（建议 16） |

**非决策但需知悉**：R-3 模型兼容性验证（S2 内执行，不合格退回 SDK＋Pydantic）；R-5 需求未定义「不适用」触发条件（保留枚举不产出，记已知限制）；R-7 文档遗留（总纲 §10.1 标记、阶段五 §8 页数口径、说明书 §11）不影响开发。

---

*本摘要为提取件，未修改任何原有项目文档或代码。*
