# 模块开发组织方案 v1

> 性质：开发组织讨论稿（非冻结）。依据：阶段二 §4/§5、阶段五 §3–§4、阶段四 §3、阶段六 §2–§7、[API_CONTRACT_V1](../../API_CONTRACT_V1.md)、41 个工作包。
> 原则：**不新增/合并不存在的模块**；不改变依赖方向；不重复定义其他模块的数据与规则。
> 模块说明书见 `modules/`；依赖图见 [MODULE_DEPENDENCY_MAP_V1.md](MODULE_DEPENDENCY_MAP_V1.md)。

---

## 1. 模块总览（12 业务模块 + shared）

| ID | 模块 | 核心职责 | 对应 P0 功能 | 领域对象 / 表 | 提供 API | 调用其他模块 |
|---|---|---|---|---|---|---|
| **M01** | `identity` | 注册、登录、会话、`CurrentUser`、归属校验、admin 守卫 | F-01（身份基础）、D-105 注册 | User、UserSession / `users`、`user_sessions`、`audit_logs` | AUTH-01～04 | 无（仅 `shared`） |
| **M02** | `planning` | 计划与需求的增删改、暂搁、需求快照 | F-01、F-02 | RentalPlan、Requirement / `rental_plans`、`requirements` | PLAN-01～04、REQ-01～04 | identity |
| **M03** | `property` | 房源 CRUD、四态（仅用户改）、归属 | F-03 | Property / `properties` | PROP-01～05 | planning |
| **M04** | `archive` | 材料与引用、信息项状态机、来源断言、历史、差异、待复核 | F-04、F-05（持久化侧）、F-06、F-07、F-08、F-22、F-23、F-24、F-26 | Material、MaterialLink、InformationItem、SourceAssertion、InformationHistory、DifferenceRecord / 7 张表 | MAT-01～10、ITEM-01～09、DIFF-01 | property、shared（Storage） |
| **M05** | `viewing` | 看房记录、清单生成、观察、整理入队 | F-09、F-10、F-11（来源侧） | ViewingRecord、ViewingObservation（+ checklist JSONB） / `viewing_records`、`viewing_observations` | VIEW-01～07 | property、archive（读有效值） |
| **M06** | `communication` | 沟通记录、版本不可变、修改触发提取 | F-16 | CommunicationRecord/Version / `communication_records`、`communication_versions` | COMM-01～04 | property |
| **M07** | `extraction` | ExtractedClaim 持久化、五档处置、对齐去重、D-100 资格派生 | F-05（分诊侧）、F-11、F-17、F-25 | ExtractedClaim / `extracted_claims`（＋写 archive/issue） | COMM-05、CLAIM-01 | archive、viewing、communication、issue |
| **M08** | `verification` | 核对任务、十项初始化、字面对照、逐项处置、资格装配 | F-18、F-19、F-20 | VerificationTask/Item / `verification_tasks`、`verification_items` | VER-01～05 | property、archive、extraction |
| **M09** | `issue` | 问题三态、依据关联、日志 | F-12 | Issue、IssueLink、IssueLog / `issues`、`issue_links`、`issue_logs` | ISSUE-01～06 | property |
| **M10** | `comparison` | 方案、维度增删排序、生成快照、stale 派生（A3） | F-13、F-14、F-15 | ComparisonPlan/Dimension/Result / `comparison_plans`、`comparison_dimensions`、`comparison_results`、`comparison_plan_properties`、`comparison_summaries` | CMP-01～09（10 暂缓） | planning、property、archive、issue |
| **M11** | `agent` | Job 六态、租约、重试、三键幂等、Worker、`LlmPort`、4 个任务 | F-05（异步执行）、F-11/F-17/F-18 的 LLM 侧 | AgentJob / `agent_jobs` | JOB-01～02 | 无（经 `LlmPort` 端口；回调各模块应用服务） |
| **M12** | `admin` | 概览聚合、演示重置、任务监控 | F-21 | 全表 `is_demo` / `audit_logs` | ADM-01～03 | identity、agent |
| **S** | `shared`（不计入业务模块） | 错误体系、分页、时钟、ID、事务、`StoragePort`、日志 | — | — | — | 被全部模块使用 |

> 依赖方向与阶段二 §5.2 一致，**未做任何调整**。

---

## 2. 分层与代码结构（A1）

| 模块类型 | 模块 | 目录结构 | 说明 |
|---|---|---|---|
| **复杂** | `archive`、`extraction`、`agent` | `api.py + service.py + domain.py + repo.py + schemas.py` | `domain.py` 承载状态机（I1–I8）、不变量、资格派生、差异裁决 |
| **简单** | `identity`、`planning`、`property`、`viewing`、`communication`、`verification`、`issue`、`comparison`、`admin` | `api.py + service.py + repo.py + schemas.py` | 状态与规则写在 `service.py`；**规则变复杂时才补 `domain.py`** |

**通用约束**
1. `api` 只做认证、校验、路由、错误映射；不写业务规则、不写 SQL。
2. 跨模块只调用对方 `service`／`query`；**禁止 import 对方 `repo`／ORM 模型**。
3. 一个用例一个事务；跨模块写由调用方 service 编排（如 extraction 入档）。
4. `shared` 只放工具，不放业务规则。
5. 模块内的 `schemas.py` 只定义本模块 DTO；跨模块传递用对方公开的 DTO。

---

## 3. 41 个工作包 → 模块映射

| 工作包 | 归属模块 | 说明 |
|---|---|---|
| INF-1 骨架 | S（全局） | 跨模块，先于一切 |
| INF-2 迁移四批 | S（全局） | 数据层，跨模块 |
| INF-3 本地部署 | S（全局） | 与模块无关 |
| INF-4 种子与重置 | M12 + 全模块 | 数据覆盖 12 模块，**由 admin 持有脚本、各模块提供种子片段** |
| INF-5 契约 v1 | S（全局） | 前后端唯一依据 |
| INF-6 环境统一 | S（全局） | 与模块无关 |
| BE-1 | M01 | |
| BE-2 | M02 | |
| BE-3 | M03 | |
| BE-4 材料 | M04 | |
| BE-5 信息项状态机 | M04 | |
| BE-6 差异 | M04 | |
| BE-7 待复核 | M04 | |
| BE-8 看房 | M05 | |
| BE-9 沟通 | M06 | |
| BE-10 提取与分诊 | M07 | |
| BE-11 合同核对 | M08 | |
| BE-12 比较 | M10 | |
| BE-13 问题 | M09 | |
| BE-14 后台接口 | M12 | |
| AG-1～AG-4 | M11 | |
| FE-0～FE-10 | **跨 M01–M12**（按页面组织，非按模块） | 前端工作包与后端模块不是 1:1，见 B2 方案 |
| QA-1～QA-4 | 全局 | 跨越模块 |
| INT-1～INT-2 | 全局 | 集成与验收 |

### 3.1 复核结论

| 检查项 | 结论 |
|---|---|
| 无归属的工作包 | **无**（41 个全部落到模块或全局） |
| 被多模块重复负责 | **INF-4**：脚本在 M12，但种子内容来自各模块 → 需明确"admin 持有脚本，模块提供 fixture 片段"，避免重复实现 |
| 职责交叉 | **M04 与 M07**：入档写路径（item＋assertion＋回指）由 M04 实现，M07 只编排调用 → 写路径**只能有一处**，已在模块说明中固化 |
| 缺失的基础工程 | **无**；`docs/ctx/<module>.md`（上下文包）尚未创建，属 INF-5 的延伸，建议在契约冻结后补 |
| 缺失的集成任务 | **已有** INT-1（三次联调）／INT-2（验收演示） |
| 模块粒度问题 | **M04 承载 4 个工作包（约 5.4 人日）**，为最大模块，风险集中；建议由同一人连续负责，不拆分 |

---

## 4. 模块→页面映射（供前端组织参考）

| 模块 | 主要页面（页面清单编号） |
|---|---|
| M01 | F01 登录、F02 注册、F03 隐私 |
| M02 | F04 计划列表、F05 新建、F06 工作台、F08 需求 |
| M03 | F07 添加房源、F11 工作台外壳 |
| M04 | F12 档案、F13 候选、F14 差异、F15 来源历史、F16 手动录入、F17 材料、F18 原文、F19 删除影响 |
| M05 | F20 看房列表、F21 单次记录 |
| M06 | F22 沟通列表、F23 详情 |
| M07 | F13/F21/F23 的条目处置区（无独立页面） |
| M08 | F24 发起、F25 十项 |
| M09 | F26 列表、F27 详情 |
| M10 | F09 方案、F10 结果 |
| M11 | 无独立页面；任务态显示在 F10/F17/F21/F23/F25 |
| M12 | A01 概览、A03 重置、A04 确认、A05 监控 |

---

## 5. 共享能力（必须先提供）

| 能力 | 归属 | 为什么优先 |
|---|---|---|
| `settings`／错误体系／分页／日志 | S | 所有模块 import |
| `MetaData(naming_convention)`＋迁移框架 | S | 所有模型依赖 |
| `CurrentUser`／`Ownership` | M01 | 所有接口的鉴权底座 |
| 枚举与常量（`constants/`） | S | 前后端同源，防自造词 |
| `StoragePort` 实现 | S | M04 上传依赖 |
| `ArchiveCommand.confirm/exclude/restore/recheck` 签名 | M04 | M07/M08 调用，**必须最早冻结** |
| `ClaimAligner`／资格派生函数签名 | M07 | M08 依赖 |
| `GET /jobs/{id}` 契约 | M11 | 5 个前端模块轮询 |

---

## 6. 模块间协作规约

1. **契约优先**：跨模块调用以 `API_CONTRACT_V1.md` 的 DTO 与函数签名为准；任何签名变更须通知下游。
2. **写路径唯一**：进入正式档案的写入只经 M04；M07 的处置通过调用 M04 完成，不直接写 `information_items`。
3. **读路径走 Query**：M08/M10 读取档案一律走 M04 的 `ItemQuery`，不查表。
4. **事务边界**：一个用例一个事务；跨模块编排在调用方 service（如 `extraction.dispose` 内完成 archive＋issue 的写入）。
5. **禁止**：跨模块直接写对方表、在路由里拼 SQL、`domain` 层 import `pydantic_ai`。
6. **A3**：`stale` 只在 M10 读取时派生，不在 M04/M02 写字段。

---

## 7. 待 API 评审同步的事项

| 事项 | 影响模块 | 现状 |
|---|---|---|
| 契约 §5 的 C-1（`DELETE /comparisons/{cid}/properties` 改路径参数） | M10、前端 | 契约已改，阶段五待同步 |
| Q-API-1（材料解除引用 UI） | M04、前端 | 接口已定义，UI 待确认 |
| Q-API-2（需求暂搁恢复） | M02 | 未定义接口 |
| ADM-06 审计路由 | M12 | 本期不实现 |
| 字段级 Schema 命名 | 全部 | 契约已给，若评审改名需同步 `schemas.py` 与 fixture |
