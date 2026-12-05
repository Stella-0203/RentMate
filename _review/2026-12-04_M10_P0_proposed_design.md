# M10 P0 方案设计与跨模块依赖校验

日期：2026-12-04  
仓库：`D:\PythonProject\RentMate`  
性质：**只读方案设计**。未修改代码、文档、测试、配置或数据库；未创建 Migration；未开始 M10 实现；未执行 Git 写操作。  
输入：`_review/2026-12-04_M10_P0_decision_material.md`、`_review/M10_M12_combined_readiness_review.md`、现行总纲/产品/需求/阶段二至六、API 契约/OpenAPI/ENUM/Mock、M02/M03/M04/M08/M09 代码。  
说明：本文包含第一轮/第二轮分析与**最终冻结决策**；冻结口径见下方“最终冻结决策摘要”与 §9.7。第一轮/第二轮中的备选与待决标记保留为审查过程，与冻结规则冲突时以冻结摘要和 §9.7 为准。

> **第二轮评审修订（2026-12-04）：** 保留第一轮方案与依据（§0–§8），不删除第一轮内容；第二轮定向复核见 **§9**，第一轮中被取代的表述已加“第一轮原文/第二轮修订”标注。与第一轮冲突之处（尤其 G-1 的“直接采用 12 码/3 项默认维度”、G-2 的 trim-only、G-3 的 confirm_status 结论、G-4 的多 hard 合并）**以 §9 为准**。第二轮结论：ENUM 的 12 码是“初始示例（不是闭集）”，不是正式目录；不得直接当作 canonical；应先统一现有正式目录，再按需最小扩展。

**第二轮修订记录：**

| 项 | 第一轮 | 第二轮 | 依据 |
|---|---|---|---|
| G-1 目录/默认维度 | 12 码候选、默认 3 项 | **不直接采用 12；正式目录 v1＝3 码；默认 2 项** | §9.1；ENUM `:81`；`constants.py:20-35`；空数据查询 |
| G-2 多条件 | `condition_label` trim 精确 | **`normalize_text` 对齐键；snapshot 保留原文列表；无法对齐＝no_info** | §9.2；D-102；`alignment.py:54-59` |
| G-3 recheck | A1＋可选 confirm_status | **P-3 冻结：A1 五值映射；ResultCell/ResultDTO 不暴露 confirm_status** | §9.3；D-94；ENUM 五值 |
| G-4 match | 多 hard unknown 优先 | **明确 mismatch 优先于 unknown；偏好仍不产出** | §9.4；需求 §4.8 |
| G-5 stale | 部分事件 | **26 项事件矩阵＋证据-only 证明** | §9.5；A3/F-15 |
| M10-0 | 任务清单 | **分阶段入口门槛＋工作包验收** | §9.6 |

---

## 最终冻结决策摘要（M10 Alpha，2026-12-04）

> 以下为 **P-1～P-4 已冻结业务规则**与已确定技术默认。第一轮/第二轮的备选、待决标记不再具有决策效力；历史分析保留用于追溯。

### P-1 canonical item_code 与默认比较维度（已冻结）

- 正式目录 v1 仅 3 码：`rent_monthly`、`payment_terms`、`deposit_amount`。
- 默认比较维度仅 2 项：`rent_monthly`（租金）、`deposit_amount`（押金）。
- `payment_terms` 保留为正式**可选**比较维度，不默认加入每次比较。
- 不将 ENUM/Mock 的 12 个示例 code 整体升级为正式目录。
- `other_fees` 不作为默认单值比较维度；保留候选/自定义。
- `rent_monthly` 保留原 code，不改名。
- `payment_terms` 与 `payment_cycle` 不合并；`payment_cycle` 不进入 v1。
- 其他候选 code 不因本次决策自动成为正式目录。
- M04/M07/M11、ENUM、OpenAPI、Mock、Fixture 必须与 v1 一致；历史数据无法安全映射时保留原样，不做猜测式映射。

### P-2 多条件与多值信息项（已冻结）

- 不新增 Condition 实体或独立稳定 ID。
- `condition_label` 是内容对齐键，不是稳定 ID。
- 不使用 `group_id` 跨房源对齐。
- 条件文本使用既有 `normalize_text`：去首尾空白、连续空白折叠为一个普通空格、casefold；**保留词语内部空格**，因此 `"含 物业费"` 与 `"含物业费"` 是不同条件键。
- snapshot 内部保留 `condition_labels` 原文列表。
- 同一维度、同一条件对应多个信息项且无法可靠确定唯一有效值时：
  - 不任意选择；ResultCell 用 `info_status=no_info`＋明确 `value_display`；
  - snapshot 保留全部候选值及必要来源信息（`candidates`），不能只保留一个展示值；
  - 不得用任一候选值计算 hard 条件的 `match/mismatch`，`match_status=undetermined`；
  - API 可只返回一个 ResultCell，但 `value_display` 必须披露“存在多个候选值/歧义”；
  - 只有能可靠确定唯一有效值时，才允许正常展示并参与匹配。

### P-3 ResultCell 不暴露 confirm_status（已冻结）

- Alpha 阶段不在 ResultCell/ResultDTO 中新增或暴露 M04 原始 `confirm_status`。
- 明确区分：M04 原始确认状态（内部）／ResultCell 五值 `info_status`／`match_status`。
- 不新增第六个 `info_status`，不改变既有五值状态体系。
- M04 `confirm_status=recheck` 派生：
  - 有未决差异 → `info_status=difference`；
  - 无未决差异 → `info_status=pending`；
  - `match_status=undetermined`。
- `value_display` 用“待复核（参考值）”披露；不通过新增字段。
- M08 合同核验 recheck 与 M04 档案 recheck 完全不同，不得混用。

### P-4 来源删除与 stale（已冻结）

- 已确认信息项的有效来源被删除、导致来源失效：必须触发相关比较 stale。
- 仅新增同值证据，且没有改变有效信息、信息状态或比较结论：不触发 stale。
- 新增证据若导致有效值、来源有效性、信息状态或比较结论变化：必须触发 stale。
- 差异开启/关闭、recheck 等影响比较输入状态的事件，必须由 M04 提供可靠变化信号。
- M10 不得用临时补偿逻辑掩盖 M04 变化信号缺失。

### 技术默认（已确定，仍需 M10-0 验收）

- 维度变化使用 `comparison_plans.updated_at`（CMP-04 实际变化时 bump）。
- CMP-07 使用 `idempotency_key`＋`request_hash`。
- M02 提供 `PlanQuery`；M03 提供 `PropertyQuery`；M04 提供 `comparison_input_state`；M09 提供 `open_count`。
- M04 变化信号按 §9.5 事件矩阵落实。
- 这些技术方案必须通过 M10-0 的接口契约与测试验收，不代表可跳过实现验证。

---

## 0. 方案总览

| 决策组 | 冻结方案（M10 Alpha） | 是否阻断 M10-A |
|---|---|---|
| 目录与默认维度 | **P-1 冻结：正式目录 v1＝`rent_monthly/payment_terms/deposit_amount`；默认 2 项 `rent_monthly/deposit_amount`；`other_fees` 不默认；不采用 12 码整体正式化** | 阻断 CMP-02/F09；目录统一阻断 CMP-07 对齐 |
| 多条件 | **P-2 冻结：`ResultDTO.rows[]` 增加可选 `condition_label`；同维度按条件多行；`normalize_text` 对齐；同条件多值→`no_info`＋display；snapshot 保留 `condition_labels` 与全部 `candidates`** | 阻断 CMP-07 的 F-26 |
| recheck | **P-3 冻结：有未决差异→`difference`，无未决差异→`pending`；`match_status=undetermined`；ResultCell/ResultDTO 不暴露 `confirm_status`** | 阻断 F-23/F-14 展示口径 |
| match | **冻结：Alpha 只对 hard 条件产出 `match`/`mismatch`；preference 只展示实际值（`match_status=null`）；未知/歧义→`undetermined`；多 hard 明确 mismatch 优先** | 阻断 F-14 |
| stale | **P-4 冻结：维度用 `comparison_plans.updated_at`；需求/信息项用“ID 集合＋非 excluded 数量＋max(updated_at)”派生；来源删除/差异/recheck 必须由 M04 信号触发；仅新增同值证据不 stale；不写 `stale_at`** | 阻断 F-15 |
| CMP-07 幂等 | **技术默认：`comparison_results` 增加 `idempotency_key`＋`request_hash`，唯一 `(created_by,idempotency_key)`；同键同比较重放，同键不同比较冲突** | 阻断 CMP-07 契约验收 |
| M04 stale 信号 | **P-4 冻结：差异开启、已确认项来源删除时 bump `information_items.updated_at`；仅新增同值证据不 bump；不新增列** | 阻断 F-15 差异/来源 stale |
| 查询接缝 | **技术默认：M02 `PlanQuery.owned_summary`；M03 `PropertyQuery.list_for_plan`；M09 `IssueQuery.open_count`；M10 不 import ORM** | 阻断 CMP-01～09 合规实现 |

**依赖顺序：** P-1～P-4 已冻结；不再等待产品决策。先做正式目录 v1（C-1）与查询接缝（S-1a/S-1b/S-2/S-3），再修 M04 stale 信号（C-2），随后 0014/M10-A/生成验收。维度 stale（S1）和幂等（I1）是 0014 的前置技术口径。

---

## 1. 跨模块依赖与数据来源

### 1.1 依赖图与边界

```text
M10 comparison
  ├─ M02 planning：active requirements（硬性/偏好、维度、值、updated_at）
  ├─ M03 property：房源归属、id/name/status、默认排除规则
  ├─ M04 archive：effective_values（确认状态/差异/来源/值/updated_at）
  ├─ M09 issue：tracking issue 计数
  └─ M01 identity：CurrentUser / 归属链

M10 不直接依赖：
  M05 viewing（看房不是比较前置）
  M07 extraction（Claim 不进入比较单元格；档案值已经过 M04）
  M08 verification（合同核验任务/十项不进入比较）
  M11 agent（summarize_comparison 为 P1 暂缓）
```

**硬边界：**

- M10 只读 M02/M03/M04/M09 的公开应用服务/查询，不 import 对方 ORM/Repository。
- M10 只写自己的 5 张表；不写 M04/M09/M02/M03。
- M10 不读 M08；`M08 recheck` 与 `M04 confirm_status=recheck` 不得混用。
- M10 不读取材料/合同/沟通正文；快照只保存比较所需的 DTO 值/状态/来源引用。

### 1.2 M02 planning

| 项 | 内容 |
|---|---|
| 读取入口 | `RequirementQuery.for_plan(db, plan_id, user_id) -> tuple[RequirementDTO,...]` |
| 返回范围 | 仅 `status=active`、`deleted_at IS NULL`；排除 `shelved`/`deleted` |
| 关键字段 | `id`、`plan_id`、`name`、`content`、`kind`（hard/preference）、`dimension`（1–32）、`item_code?`、`unit?`、`operator?`、`value_number?`、`value_text?`、`importance?`、`status`、`updated_at` |
| 状态/更新 | 创建、PATCH、暂搁、软删除都会更新 `updated_at`；M02 查询只返回 active，因此“需求被暂搁/删除”表现为当前 active 集合变化 |
| 对 M10 的用途 | 生成时取需求快照；`kind` 决定硬性/偏好；`dimension`/`item_code` 用于与比较维度/单元格关联；`updated_at` 用于 stale |
| 缺口 | 需求读取本身无缺口；但**计划归属**目前只有 `service.get_owned_plan` 返回 ORM。建议 M02 增加 `PlanQuery.owned_summary(plan_id,user_id) -> PlanSummary{id,name}`，M10 的 plan_id/cid 归属校验使用它；需求 active 集合变化用 `for_plan` 比较 |
| 证据 | `backend/app/modules/planning/queries.py:21-48`；`planning/service.py:151,231`；`planning/repo.py:250-283` |

**设计结论：** M10 快照保存 requirement 的 `id`、`updated_at` 和业务字段；stale 读取时用 `for_plan` 当前 active 集合与快照比较：
- ID 集合不同（新增/暂搁/删除）→ `requirement_changed`；
- 任一 `updated_at > result.created_at` → `requirement_changed`。

### 1.3 M03 property

| 项 | 内容 |
|---|---|
| 读取入口 | 现有 `service.get_owned_plan`、`list_properties`、`get_owned_property` 返回 ORM；`PropertyDTO` 有 id/plan_id/name/source/status/计数，**没有 DTO 级按计划列表 Query** |
| 关键字段 | `id`、`plan_id`、`name`、`status`（to_learn/considering/abandoned/signed）、`created_at`、`updated_at`（表有，DTO 无） |
| 默认排除 | `enters_new_comparison(status)`：abandoned/signed 默认不进入**新比较的选择列表**；用户可以显式加入；历史结果不因状态变化删除/重写 |
| 对 M10 的用途 | 校验比较方案/房源归属；生成时取参与房源的 id/name/status；列名快照；默认排除只影响 F09 选择列表，不影响已显式加入的房源 |
| 缺口 | 没有不暴露 ORM 的只读 Query；M10 直接 import M03 ORM 会越界。建议增加 `PropertyQuery.list_for_plan` 返回 id/name/status |
| stale | 房源 name/status 变化**不触发** comparison stale：历史快照保留当时的列名；status 只影响“新比较默认选择”，不改变事实值。M03 `updated_at` 在 PATCH 中当前也未 bump，M10 不应依赖它 |
| 证据 | `property/service.py:22-29,57-72`；`property/schemas.py:47-64`；`property/repo.py:67-80` |

**设计结论：**
- CMP-02/CMP-05 显式传入的房源视为“用户显式加入”，允许 abandoned/signed；服务端只校验同计划/归属，不按 status 过滤。
- 生成时使用 `comparison_plan_properties` 的完整集合；不静默排除。
- 默认排除由 F09 前端选择列表执行（调用 M03 的 `enters_new_comparison` 或等价逻辑）；服务端不替用户重选。
- M10 不比较 property.updated_at；房源改名/改状态不使历史结果 stale。

### 1.4 M04 archive

| 项 | 内容 |
|---|---|
| 读取入口 | `effective_values(db, user, property_ids) -> list[EffectiveValueView]` |
| 返回范围 | 每个 property 的**非 excluded** 信息项；按 property 顺序去重 |
| 关键字段 | `ItemDTO` 全部字段：`id`、`property_id`、`item_code?`、`name`、`category`、`nature`、`value_type`、`value_text/number/bool/unit`、`condition_label?`、`group_id?`、`confirm_status`、`has_open_difference`、`source_status`、`baseline_value_*`、`assertion_count`、`version`、`updated_at`；扩展 `has_available_source`、`has_baseline`、`effective` |
| 状态 | `confirm_status`：pending/confirmed/recheck/excluded；`has_open_difference`：派生；`source_status`：available/partial_deleted/unavailable；`effective = confirmed && !has_open_difference` |
| 更新机制 | 确认/排除/恢复、归档 Claim、差异解决、recheck 处置、来源实质修改会 bump `updated_at`；差异开启、recheck uncertain 打开差异**不 bump**；材料删除仅独占 pending 候选 bump，已确认项来源失效**不 bump**（见 §4.8） |
| 对 M10 的用途 | 生成时取每个参与房源的有效值/状态/来源/条件；`updated_at` 用于 stale；`condition_label` 用于多条件行；`source_status` 用于来源披露；`has_open_difference` 用于 info_status |
| 缺口 | ① 差异开启/来源删除 stale 信号缺失；② 没有“全量非 excluded 项状态摘要”查询，M10 若只靠 `effective_values` 无法高效、合规地算 stale（尤其新项/排除/恢复）；③ recheck 映射未定义；④ 多条件 ResultCell 契约未定义 |
| 证据 | `archive/items_service.py:449-487`；`item_schemas.py:310-319`；`archive/difference_service.py:103-149,195-196`；`archive/recheck_service.py:118-125,303-334,515-533` |

**设计结论：**
- 生成用 `effective_values`；stale 用新增 M04 只读查询 `comparison_input_state`（见 §1.8/S-3）：对每个 property 返回**非 excluded** item 的 `count` 与 `max(updated_at)`；M10 用它检测新项/排除/恢复/状态变化，不直接读 M04 表。
- M04 必须修复差异开启/来源删除的 `updated_at`（C-2）；M10 不在自己侧补偿。
- recheck 映射按 §3.3。
- 材料删除后的 `source_status=unavailable` 通过 `effective_values` 进入新结果；旧结果 stale 由 C-2 修复后的 `updated_at` 触发。

### 1.5 M09 issue

| 项 | 内容 |
|---|---|
| 读取入口 | 现有 `service.list_issues(db, property_id, user_id, page, size, status)` 返回 ORM 行；`repo.count_open(db, property_id)` 返回 tracking 计数 |
| 状态 | `tracking`（未处理）、`resolved`（已解决）、`closed_unresolved`（关闭但未解决） |
| 对 M10 的用途 | `open_issue_count`：参与房源中 `tracking` 问题总数；仅参考，不参与评分/匹配 |
| 缺口 | 没有公开 `IssueQuery.open_count` / `open_by_property`；M10 直接 import M09 repo 越界；`list_issues` 返回 ORM，不适合跨模块 |
| stale | 问题变化**不触发** comparison stale：A3 不包含 issue；F-15 不包含问题；`open_issue_count` 是生成时参考快照。历史结果保留旧计数；用户重算获得新计数 |
| 证据 | `issue/service.py:154-165`；`issue/repo.py:146`；阶段五 `RentMate 模块接口与数据交互设计说明_阶段五.md:131` |

**设计结论：** S-2 增加 `IssueQuery.open_count(property_id,user_id) -> int`（tracking only、归属校验 404）；M10 生成时对参与房源求和。`open_issue_count` 不参与 stale。若未来需要逐条 issue 详情，再增加 `open_by_property`，本期不做。

### 1.6 M08 verification

| 项 | 内容 |
|---|---|
| 对象 | `verification_tasks` / `verification_items`；固定十项；`status` 由 `completed_at`/`closed_at` 派生（processing/completed/closed）；`closed_reason=user_recheck`；十项快照 |
| recheck | `POST /verifications/{vid}/recheck` 关闭旧 task、创建新 task/十项/快照/新 queued Job；旧 task 只读；Job succeeded 不允许重核 |
| 与 M10 的关系 | **无直接关系**。M08 不写 M04 信息项，不参与比较；M10 不读 verification_tasks/items |
| 与 M04 `recheck` 的区别 | M08 recheck 是**合同核验任务重核**；M04 `confirm_status=recheck` 是**来源修改复核后的信息项状态**（F-23）。两者对象、状态机、入口、后果均不同；不能把 M08 recheck 映射为 comparison 的 recheck |
| 证据 | 契约 §3.10/§4.8；`API_CONTRACT_V1.md:405-419,546-552`；`backend/app/modules/verification/service.py`；M08 验收报告 |

**设计结论：** M10 只处理 M04 `confirm_status=recheck`；如果产品希望“M08 合同核对结果进入比较”，那是新增跨模块能力，不是当前 M10 设计，需另立需求。

### 1.7 M05/M07/M11

| 模块 | 与 M10 的关系 | 结论 |
|---|---|---|
| M05 viewing | 无直接依赖；没有看房记录也可以比较（需求 §4.8.2） | 不读 M05 |
| M07 extraction | 无直接依赖；Claim 不进入比较单元格；看房/沟通的值须经 M04 确认/断言后进入 `effective_values` | 不读 M07 |
| M11 agent | `summarize_comparison` P1 暂缓；M10 不调用 | 本期不接 M11；`comparison_summaries` 表可建但不写 |

### 1.8 缺口汇总与新增查询

| 编号 | 缺口 | 归属 | 建议 |
|---|---|---|---|
| C-1 | `item_code` 正式目录与 ENUM/Mock 不一致 | M04/M07/M11/M10 | **第二轮修订：不冻结 12 码；先统一正式目录 v1（3 码）＋显式 legacy 列表，见 §9.1** |
| C-2 | M04 差异开启/来源删除不 bump `item.updated_at` | M04 | 集中 helper；差异开启、来源删除时 bump `updated_at`；不新增列 |
| S-1a | M03 无 DTO 级 `PropertyQuery` | M03（成员 B） | `list_for_plan(plan_id,user_id) -> PropertySummary[]` |
| S-1b | M02 无 DTO 级计划归属查询 | M02（成员 B） | `PlanQuery.owned_summary(plan_id,user_id) -> PlanSummary`；M10 所有 plan/cid 归属校验使用 |
| S-2 | M09 无公开 `IssueQuery` | M09（项目负责人） | `open_count(property_id,user_id) -> int`（可选 `open_by_property`） |
| S-3 | M04 无“非 excluded 项状态摘要”查询 | M04 | `comparison_input_state(property_ids) -> {property_id: count, max_updated_at}`；只读、归属校验 |
| S-4 | M10 自身无表/模块/API/测试 | M10 | 0014＋module＋CMP-01～09 |
| S-5 | 契约缺多条件/recheck/幂等/默认维度字段 | 契约 owner | 本文 §3/§5 同步 |
| S-6 | app/migrator 双角色/列权限未落地 | 部署/测试基础设施 | 0014 可写 GRANT 则写；否则记录待办，TC-CMP-06 降级为代码层＋部署检查 |

---

## 2. `item_code` 目录统一

### 2.1 问题

- 代码正式目录只有 `rent_monthly`、`payment_terms`（`backend/app/domain/constants.py:20-35`）。
- ENUM/Mock/Fixture 使用 `rent_amount`、`deposit_amount`、`payment_cycle`、`other_fees`、`lease_term`、`handover_condition`、`repair_liability`、`usage_restriction`、`early_termination`、`deposit_refund`、`layout`、`area`（`ENUM_DICTIONARY_V1.md:81`；`mock/fixtures/comparison_result.json:14,39,64`；`requirements_list.json:15,66`）。
- Agent 提示词只列正式目录＋已有自定义代码（`archive/context.py:105-107`；`agent/commitments.py:226`；`agent/organize.py:162`）；真实提取更可能输出 `rent_monthly/payment_terms`，与 Mock/默认维度的 `rent_amount` 不对齐。
- M08 固定十项是另一套 code（`rent/deposit/payment_cycle/other_fees/lease_term/handover/repair/usage_limit/early_exit/deposit_refund`）；C-3 明确不得自动匹配十项。

### 2.2 canonical item_code 建议目录

> **第一轮候选清单，不是正式目录。** 第二轮复核结论见 §9.1：ENUM 的 12 码是“初始示例（不是闭集）”，不能直接作为 canonical；应先统一现有正式目录并最小扩展。

> 目的：给 M10 默认维度、M04 档案展示、M07/M11 提取提示词一个唯一、可测试的目录。  
> `category`/`nature` 当前是自由字符串（ENUM `:70-71`），以下使用产品建议值；**不改变“开放目录”原则**：未知代码仍可读写，只是不进入默认维度/不自动匹配。

| code | 中文名 | category（建议） | nature（建议） | value_type（建议） | unit（建议） | 适用范围/备注 |
|---|---|---|---|---|---|---|
| `rent_amount` | 租金 | 租金与费用 | 费用信息 | number | 元/月 | 月租金；与 M08 `rent` 语义相近但**不自动映射** |
| `deposit_amount` | 押金 | 租金与费用 | 费用信息 | number | 元 | 押金金额；M08 `deposit` 不自动映射 |
| `payment_cycle` | 付款周期 | 租赁条件 | 条件约定 | text | — | 如“押一付三”；与 M08 `payment_cycle` 同码但不因此自动匹配核验十项 |
| `other_fees` | 其他费用 | 租金与费用 | 费用信息 | number | 元/月 | 物业费/网费等；与 M08 `other_fees` 同码但不自动匹配 |
| `lease_term` | 租期 | 租赁条件 | 条件约定 | text | — | 如“一年”；M08 `lease_term` 不自动映射 |
| `handover_condition` | 交付条件 | 租赁条件 | 条件约定 | text | — | M08 `handover` 不自动映射 |
| `repair_liability` | 维修责任 | 租赁条件 | 条件约定 | text | — | M08 `repair` 不自动映射 |
| `usage_restriction` | 使用限制 | 租赁条件 | 条件约定 | text | — | M08 `usage_limit` 不自动映射 |
| `early_termination` | 退租条件 | 租赁条件 | 条件约定 | text | — | M08 `early_exit` 不自动映射 |
| `deposit_refund` | 押金退还 | 租赁条件 | 条件约定 | text | — | M08 `deposit_refund` 同码但不自动匹配 |
| `layout` | 户型 | 房屋基本情况 | 客观属性 | text | — | 如“两室一厅” |
| `area` | 面积 | 房屋基本情况 | 客观属性 | number | ㎡ | 建筑面积/使用面积需在名称/备注说明，不新增 code |

> **第二轮 v1 结论：** 上表 12 行中只有 `rent_monthly/payment_terms/deposit_amount` 进入正式目录 v1（见 §9.1.4）；其余为候选/自定义，不进入默认维度。默认维度 2 项：`rent_monthly`、`deposit_amount`。`rent_amount` 是第一轮候选，不用于 v1/默认。

**不新增的代码：** 位置/交通/通勤/设施/居住环境等产品默认类别没有正式 item_code；如果 F09 需要这些默认维度，只能：
- 用自定义 code（用户新增），或
- 由产品新增正式 code（需另立目录决策）。
本期默认维度只用上表已有 code，不擅自发明 `location/commute/facilities`。

### 2.3 映射表

> **第二轮修订：** 不再建议把 `rent_monthly` 改名为 `rent_amount`；正式目录 v1 保留 `rent_monthly`。本表第一轮的 `rent_monthly→rent_amount` 仅作为历史候选，不作为实现依据；以 §9.1 为准。

| 现有来源 | 旧/现有 code | canonical | 是否安全自动映射 | 处理建议 |
|---|---|---|---|---|
| 代码正式目录 | `rent_monthly` | `rent_monthly`（v1） | 是（identity） | **第二轮：保留 `rent_monthly`，不更名**；Mock/默认维度改用它；如未来产品确认改名，再显式迁移 |
| 代码正式目录 | `payment_terms` | `payment_terms`（v1） | 是（identity） | 保留为付款方式；**不与 `payment_cycle` 合并**；v1 默认维度不使用它（3 项时可选） |
| ENUM 12 码 | 同 code | 仅 `deposit_amount` 进入 v1 | **否（第一轮误标为 identity）** | 第二轮：ENUM 12 是候选示例，不是正式目录；只把 `deposit_amount` 加入 v1，其余保持候选；见 §9.1 |
| Mock/Fixture | `rent_amount/deposit_amount/other_fees/usage_restriction` 等 | 仅 `deposit_amount` 进入 v1 | **否（第一轮误标为 identity）** | 第二轮：Mock 不是业务规则；默认维度 v1 用 `rent_monthly/deposit_amount`；Mock 需按 v1 修正；见 §9.1 |
| M08 十项 | `rent/deposit/payment_cycle/other_fees/lease_term/handover/repair/usage_limit/early_exit/deposit_refund` | 无 | **否** | 保持 M08 独立命名空间；C-3 禁止自动匹配；M10 不读 M08 |
| 未知/自定义 | 任意 | 无 | 否 | 原样读写/展示；不进入默认维度；不按名称猜测映射 |

**关于 `rent_monthly`→`rent_amount`：** 第一轮候选映射；第二轮**不采用**，保留 `rent_monthly`。如果未来产品确认改名，只能显式迁移，不自动别名。
**关于 `payment_terms`→`payment_cycle`：** 语义不同（付款方式 vs 付款周期），不得自动映射；v1 不包含 `payment_cycle`；如产品需要付款周期，另立正式 code。

### 2.4 历史数据兼容

- 本轮只读查询确认：开发库 `rentmate` 与测试库 `rentmate_test` 的 `information_items/source_assertions/requirements/extracted_claims/verification_items/rental_plans/materials` 均 0 行（2026-12-04），没有需要回填的正式数据。
- 若未来发现旧数据：
  1. 只读盘点 `information_items.item_code` 的 distinct 值/数量、`requirements.item_code`、`comparison_dimensions.item_code`；输出清单，不自动改。
  2. 建立显式映射表（旧 code → canonical），只包含产品确认的等价关系；`rent_monthly` 保留为 v1，`rent_amount` 如存在只能显式确认后映射；`payment_terms→payment_cycle` 不列入。
  3. 用一次性迁移脚本按显式映射更新；未列入的旧 code 保持原样，作为 legacy/custom，继续可读可展示。
  4. 不删除旧 code、不按名称相似性自动匹配、不把旧 code 写入 M08 十项。
- M10 对齐只做**精确 code**；不做别名匹配。默认维度如遇 legacy code，显示 `no_info`，直到用户/迁移确认。

### 2.5 需要同步调整的模块

| 模块/文件 | 调整 | 说明 |
|---|---|---|
| `backend/app/domain/constants.py` | **第二轮：扩展正式目录 v1 到 3 码（rent_monthly/payment_terms/deposit_amount），不是 12 码** | 正式目录是 Agent 上下文来源 |
| `backend/app/modules/archive/context.py` | 使用新目录；已有自定义 code 继续追加 | 不改“开放目录” |
| `backend/app/modules/agent/commitments.py` / `organize.py` | 提示词目录随新常量 | 不新增规则，只换目录 |
| `backend/app/modules/agent/prompts/*` | 如提示词硬编码目录示例，同步 | 以常量注入为准 |
| `backend/tests/test_*agent*` / `test_claim_*` | 保留 `rent_monthly` 期望；新增 `deposit_amount`；保留 legacy 测试 | 数据为空，改测试安全 |
| `mock/fixtures/*` | 默认维度 fixture 改 `rent_monthly`（当前 `rent_amount` 为候选）；补押金 | 不把 Mock 当规则 |
| `ENUM_DICTIONARY_V1.md` | 注明“12 码为候选示例，不是正式目录；正式目录 v1 见 constants” | 不把 12 码写成闭集 |
| `M08` 十项常量 | **不变** | 独立命名空间；C-3 |
| M10 默认维度/种子 | **P-1 冻结：默认 2 项（rent_monthly/deposit_amount）**；`payment_terms` 可选不默认；默认 3 项不在本次冻结 | 与 C-1/§9.1 一致 |

**风险：** 扩展正式目录会改变 Agent 提取覆盖范围（可能多输出 deposit/other fees 等），影响提示词/测试；但当前业务表为空，是修正目录的最佳时点。`payment_terms→payment_cycle` 若强行映射会产生错误业务语义，必须保留分叉。

---

## 3. 六项 P0 业务规则方案

### 3.0 依赖顺序

```text
C-1 canonical item_code
  ├─ P0-1 默认维度（选哪些 code）
  ├─ P0-4 match（需求/维度/单元格如何对齐）
  └─ 种子/演示数据

P0-2 多条件 ResultCell
  └─ P0-4 match（同一条件行如何匹配需求）

P0-3 recheck 映射
  └─ P0-4 match（recheck 不参与匹配）

P0-5 dimension stale
  └─ 0014 / CMP-04

P0-6 幂等
  └─ 0014 / CMP-07
```

**先冻结：** C-1、P0-2（契约形状）、P0-3（info_status 映射）、P0-5/6（0014 字段）。  
**后实现：** P0-1 默认维度常量、P0-4 match 算法、CMP-07 生成。

### 3.1 P0-1 默认比较维度组

> **P-1 已冻结：默认 2 项（租金/押金），`other_fees` 不作为默认维度；`rent_monthly` 保留；`payment_terms` 为可选、不默认；12 码不整体正式化。依据见 §9.1。**

**冻结结论：默认 2 项。**

| 顺序 | name | item_code | source | 说明 |
|---|---|---|---|---|
| 1 | 租金 | `rent_monthly` | default | 月租金（现有正式 code） |
| 2 | 押金 | `deposit_amount` | default | 押金金额（新增正式 code） |

**历史记录（已被 P-1 取代）：** 第一轮曾建议 3 项 `rent_amount/deposit_amount/other_fees`；因 `other_fees` 是一对多、无稳定单值聚合，不作为默认维度。默认 3 项（第三项 `payment_terms`）不属于本次冻结；若未来变更，需新决策。

**为什么不选 6 项：** 默认项不是必填，用户可删；2 项覆盖 F09 主演示且矩阵窄。6 项会扩大种子/前端/演示成本；不作为默认。

**规则：**
- CMP-02 创建方案时在同一事务写入 `DEFAULT_DIMENSIONS`（第二轮 2 项），`source=default`，`sort_order=1..n`。
- 用户 CMP-04 可删除/重排/新增；删除后不自动恢复；没有“恢复默认”接口。
- 新增维度 `source=custom`；服务端拒绝客户端把自定义维度标成 `default`（只允许与默认常量完全匹配的 name+item_code+source）。
- 默认维度不是必填；允许用户删空。**0 维度时 CMP-07 仍允许生成**（≥2 房源即可）：`rows=[]`，`columns` 正常返回；F10 显示“未配置维度”提示。这是本文的技术默认，不另立业务规则。

**依据：** 总纲 D-03 `:427`；产品 `:434`；需求 `:704`；阶段一默认清单不在 P0 `:88`（低于 D-03）；第二轮目录复核 §9.1。

**影响：** 无表变更；CMP-02 写入；CMP-04 校验；测试；种子需创建 `rent_monthly`／`deposit_amount` 的 items。

**P-1 冻结范围：** 默认 2 项；默认维度删除后不自动恢复（只在 CMP-02 创建时写入）；0 维度生成按技术默认允许（返回空 rows）。默认 3 项不在本次冻结范围内。

### 3.2 P0-2 多条件下 ResultCell

**推荐：`Row` 增加可选 `condition_label`，同一维度按条件生成多行。**

**P-2 已冻结：** 条件对齐键使用 M07 现有的 `normalize_text`（空白归一＋casefold；准确含义＝去首尾空白、连续空白折叠为一个普通空格、casefold，**不删除词语内部空格**），不是 trim-only；`condition_label` 是内容键、不是稳定 ID；同条件多值判“无法对齐”。下方 JSON 仅示意结构，`item_code` 示例为 `rent_monthly`；ResultCell 不暴露 `confirm_status`。

```json
{
  "dimension": {"name":"租金","item_code":"rent_monthly","source":"default","sort_order":1,"note":null},
  "condition_label": null,
  "cells": [
    {"property_id":"...","info_status":"confirmed","match_status":"match","value":4500,
     "value_display":"4500 元/月","source_item_id":"...","source_status":"available",
     "evidence_count":2}
  ]
}
```

**生成规则：**

1. 对每个 dimension，若 `item_code` 为空：只生成一行 `condition_label=null`；所有 cell 为 `no_info`；`value_display` 显示 dimension.note 或“—”（满足“没有关联信息、也没有说明→信息不足”）。
2. 若 `item_code` 非空：从参与房源的 `effective_values` 中取 `item_code` 精确相等的项；按 `normalize_text(condition_label)` 分组。
3. 条件并集：`null`（无条件）如果存在任何归一后为空的 `condition_label` 项，则加入；其余按归一键升序（Unicode/二进制）排序；无条件行在前。
4. 每个 property × 每个 condition：
   - 恰有 1 项 → 正常 cell；
   - 0 项 → `no_info` cell；
   - >1 项 → **P-2 冻结：不任选**：`info_status=no_info`，`match_status=undetermined`，`value_display` 明确说明存在多个候选值/歧义（如“同一条件下存在 N 个信息项，无法确定唯一来源”），`source_item_id=null`；snapshot 必须在 `candidates` 中保留全部候选项的值与来源信息。
5. 条件匹配使用 `normalize_text`（上述语义：去首尾空白、连续空白折叠、casefold；保留内部空格）；不做同义词/模糊。条件标签是自由文本，用户/种子应统一用词；`"含 物业费"` 与 `"含物业费"` 不自动合并。
6. 无多条件时仍输出一行 `condition_label=null`，前端统一。
7. 快照 `snapshot_version=1` 包含 `condition_label`；内部保留 `condition_labels` 去重列表；多值 cell 保留 `candidates` 全量；无 DB 迁移。

**备选（历史，不采用）：** Cell.conditions[]（嵌套）；折叠为单值（违反 D-102/需求）；把条件提升为 dimension（会污染方案配置）。

**依据：** D-102 `:459`；需求 §3.8 `:469`；阶段三 S8 `:191`；阶段四 `:88,94,285-320`；契约当前 ResultCell 无 condition `API_CONTRACT_V1.md:432`。

**影响：** 契约/OpenAPI/Mock/前端类型；CMP-07 生成；测试“不折叠/无条件/缺失/同条件多值/候选值保留”。

**P-2 冻结范围：** 同条件多值按“无法对齐（no_info＋display）”处理；snapshot 保留 `condition_labels` 与全部 `candidates`；API 只返回一个 cell，但 value_display 必须披露多候选事实；条件并集排序为无条件在前＋归一键升序。

### 3.3 P0-3 M04 `confirm_status=recheck` 映射与展示

**先区分：** M08 `recheck` 是合同核验任务重核；M10 只处理 M04 信息项 `confirm_status=recheck`（F-23）。不要把 M08 的 recheck 写进 comparison。

**P-3 已冻结：ResultCell/ResultDTO 不暴露 M04 `confirm_status`；只保留五值 `info_status` 与独立 `match_status`。**

`info_status` 映射：

| M04 状态 | 条件 | `info_status` | `match_status` | `value_display` 冻结口径 |
|---|---|---|---|---|
| `recheck` | `has_open_difference=true` | `difference` | `undetermined` | “待复核（参考值：…）” |
| `recheck` | `has_open_difference=false` | `pending` | `undetermined` | “待复核（参考值：…）” |
| `confirmed` | 无 open difference | `confirmed` | 按 §3.4 | 正常值 |
| `confirmed` | 有 open difference | `difference` | `undetermined` | “存在待处理差异” |
| `pending` | — | `pending` | `undetermined`（如有 hard 需求） | “待确认” |
| 无信息 | — | `no_info` | `undetermined`（如有 hard 需求） | “—” |
| `excluded` | — | 不进入 `effective_values`；不生成 cell | — | — |

**冻结规则：**

- M04 原始 `confirm_status` 只在 M04 内部/服务层使用，不进入 ResultCell/ResultDTO。
- `info_status` 仍是五值派生摘要；`match_status` 独立；`has_open_difference`/`source_status` 不折叠。
- 不新增第六个 `info_status`。
- recheck 的“待复核”通过 `value_display` 披露；不新增 `display_hint`/`confirm_status` 字段。
- M08 合同核验 recheck 与 M04 档案 recheck 完全不同，不得混用。

**历史备选（已否决，仅保留审查依据）：** 曾讨论 A2 全 `difference`、B 加 `confirm_status`、C 第六值、D `display_hint`；P-3 冻结选择 A1＋`value_display`，不新增字段。

**依据：** D-94 `:451`；需求 §3.8 `:466`；产品 `:430-432`；ENUM `:176-180`；M10 说明书 `:72-73`。

**P-3 冻结范围：** 有未决差异→`difference`；无未决差异→`pending`；`match_status=undetermined`；不暴露 `confirm_status`；不新增第六值。

### 3.4 P0-4 `match_status` 计算规则

**推荐：Alpha 只对 hard 条件产出 `match`/`mismatch`；preference 只展示实际值（`match_status=null`）。**

#### 3.4.1 需求—单元格关联

1. 对每个 cell 的 source item：
   - 先找 `requirement.item_code` 非空且等于 `item.item_code` 的 active requirements；
   - 若没有，再找 `requirement.item_code` 为空且 `normalize_text(requirement.dimension) == normalize_text(dimension.name)` 的 active requirements；
   - 多个命中 → ambiguous；不做模糊/近义/名称猜测。
2. 0 个命中 → `match_status=null`（没有对应需求，不生成匹配结论）。
3. 只使用 M02 `for_plan` 返回的 active requirements；shelved/deleted 不参与。

#### 3.4.2 运算符

- 归一：`>=`/`gte`、`<=`/`lte`、`>`/`gt`、`<`/`lt`、`=`/`eq`；`contains` 仅文本。
- `in` 本期不支持（没有数组字段）→ unknown→`undetermined`。
- 空/未知 → unknown→`undetermined`。
- `operator` 是自由字符串，不因未知而报 422；比较时按 unknown 处理。

#### 3.4.3 值比较

- number：按 4 位小数量化后比较；`value_number` 缺失→unknown。
- text：`normalize_text` 后精确（`=`）或子串（`contains`）；不做同义词/模糊。
- 单位：requirement.unit 与 item.unit 都非空且不同→unknown；不换算；一方为空时按值比较，但 display 保留单位。
- boolean：requirement 没有 `value_bool`（D-108），不参与匹配。

#### 3.4.4 状态优先级

1. 若 cell `info_status != confirmed` 或 `effective=false`（pending/recheck/difference/no_info）→ 有 hard 需求时 `undetermined`；不做 match/mismatch。
2. `effective=true`（confirmed 且无 open difference）才计算；source_status=unavailable 仍可计算（D1），display 标注“来源不可查证”。
3. 多个 hard 需求（第二轮修订，见 §9.4.3）：任一明确 fail → `mismatch`；否则任一 unknown/ambiguous → `undetermined`；否则全部 match → `match`。第一轮“unknown 优先”已被取代。
4. preference：`match_status=null`，`value`/`value_display` 展示实际信息；不评分、不权重、不排名。
5. `not_applicable` 不主动产出。

**示例：**

| 场景 | 结果 |
|---|---|
| rent 4200，hard `<=4500`，item_code=rent_monthly | match |
| rent 4800，hard `<=4500` | mismatch |
| rent pending/recheck/difference/no_info | undetermined |
| operator=`lte` | 归一 `<=`，可计算 |
| operator=`in` | undetermined |
| requirement unit=元/月，item unit=元 | undetermined |
| 两个 hard：rent<=4500、rent>=3000；item=4200 | match |
| 两个 hard：一个 unknown、一个 pass | undetermined |
| preference 朝南，item 朝北 | match_status=null，展示“朝北” |

**依据：** ENUM `:181-183`；需求 §4.8.1/§4.8.2 `:708-737`；产品 `:430-432`；契约 `:288-294`；阶段四 operator 示例 `:200-208`；Mock `requirements_list.json:13-50`；C6 待讨论 `产品:432`。

**冻结结论：** Alpha 只对 hard 条件产出 `match/mismatch`；preference 只展示实际值、`match_status=null`；多 hard 采用“明确 mismatch 优先于 unknown”；需求无 `condition_label`，条件级 hard 需求本期不可表达。若未来要偏好匹配或条件级需求，需新决策/新字段。

### 3.5 P0-5 dimension/data stale 来源与触发

**推荐：`comparison_plans.updated_at` 作为维度配置版本；需求/信息项用“ID 集合＋数量＋max(updated_at)”；不写 `stale_at`。**

**备选方案（维度）：**

| 方案 | 做法 | 评价 |
|---|---|---|
| S1（推荐） | 用 `comparison_plans.updated_at`；CMP-04 实际变化 bump | 不新增列；A3 文案改一句；plan.updated_at 不是维度专用 |
| S2 | 0014 给 `comparison_dimensions` 加 `updated_at` | 字面符合 A3；违反阶段五“不新增字段”；需回写阶段四 |
| S3 | 快照存维度指纹，读取重算比较 | 不依赖时间戳；读取多一次计算；`stale_reason` 需推断 |
| S4 | 事件驱动写 `stale_at` | 与 A3“读取派生、停写 stale_at”冲突；不采用 |

#### 3.5.1 维度

- CMP-04 只有维度数组实际变化（name/item_code/note/source/顺序任一）才 bump `comparison_plans.updated_at`；无变化不 bump。
- CMP-02 创建时写入 `updated_at`。
- CMP-05/06 加/减房源**不** bump；旧结果的 columns 是历史快照，不应因房源集合变化被标 `dimension_changed`。
- stale：`comparison_plans.updated_at > result.created_at` → `dimension_changed`。
- 不新增 `comparison_dimensions.updated_at`；不写 `stale_at/stale_reason`；列保留。

#### 3.5.2 需求

- 快照保存 requirement IDs + updated_at。
- 读取时 `M02 for_plan` 当前 active：
  - 当前 active ID 集合 ≠ 快照 ID 集合 → `requirement_changed`（新增/暂搁/删除）。
  - 任一当前 `updated_at > result.created_at` → `requirement_changed`。
- 需求内容/维度/值/kind/operator/status 变化都由 updated_at 覆盖。

#### 3.5.3 信息项

- 快照保存每个参与 property 的 `item_count`（非 excluded）与 `max_updated_at`（非 excluded）。
- 读取时 M04 `comparison_input_state(property_ids)` 返回同样两项：
  - count 变化（新项/排除/恢复）或 max_updated_at > created_at → `item_changed`。
- 这覆盖：确认/排除/恢复、值/基线、recheck 进入/处置、差异开启/解决、来源删除/新增导致 `source_status` 变化、来源实质修改/消失。
- 不覆盖/不触发：
  - 仅新增同值证据且 `source_status`/值/状态/结论均不变：不 bump/不计数；不 stale（见 §4.3）。
  - 已 excluded 项的后续变化：不计入非 excluded 状态；不影响比较；不 stale。
  - 房源 name/status 变化：不 stale。
  - 开放问题变化：不 stale（`open_issue_count` 仅参考）。
  - 比较方案加/减房源：不 stale（历史 columns 保留）。
  - 维度：单独 `dimension_changed`。

#### 3.5.4 为什么不用 `effective_values` 直接算 stale

- `effective_values` 排除 excluded；排除/恢复、新 pending 项、excluded 项变化无法完整判断。
- 新增 `comparison_input_state` 是只读摘要（count + max updated_at），不返回正文，符合边界；M10 不读 M04 表。
- 不采用“M10 侧实时重算 effective values 全量指纹”：读取重、改变 A3 口径、无必要；`count+max` 足够覆盖确定性变化。

**依据：** A3 `API_CONTRACT_V1.md:429,554-557`；阶段五 `:297-303`；阶段四 `:631,644-656`；F-15 `需求:739-741`；M04 写入路径 §4.8。

**P-4 冻结：** 已确认信息项有效来源删除导致来源失效→必须 stale；仅新增同值证据且不改变有效值/信息状态/来源有效性/比较结论→不 stale；新增证据若导致上述任一变化→必须 stale。M04 负责差异开启/关闭、recheck、来源删除/新增导致 `source_status` 变化等信号；M10 不做临时补偿。仅新增同值且来源状态不变的证据不触发 stale 的结论见 §9.5.2。

### 3.6 P0-6 CMP-07 幂等策略

**推荐：I1。**

**备选方案：**

| 方案 | 落点 | 评价 |
|---|---|---|
| I1（推荐） | `comparison_results` 加 `idempotency_key`＋`request_hash` | 同表、语义清晰；0014 多两列 |
| I2 | 独立 `comparison_generation_requests` 表 | 职责分离；多一张表/JOIN |
| I3 | 指纹包含 key | 无 schema 变更；同键不同输入无法识别，弱 |
| I4 | 取消 Idempotency-Key | 违反 ERROR_CODE/OpenAPI；重试可能重复，不采用 |

**表字段：**

```text
comparison_results
  idempotency_key varchar(128) NULL
  request_hash    char(64)     NULL
  UNIQUE (created_by, idempotency_key) WHERE idempotency_key IS NOT NULL
  CHECK (idempotency_key IS NULL) = (request_hash IS NULL)
```

**语义：**

| 请求 | 行为 |
|---|---|
| 首次 key K，comparison C | 生成结果 R；`replayed=false`；存 `(created_by, K, request_hash=hash(user,C), R)` |
| 同 K、同 C 重试 | 返回 R；`replayed=true`；不重算、不新增 |
| 同 K、不同 C | `409 STATE_ILLEGAL`（键冲突）；不新增 |
| 同 K、同 C，外部输入已变化 | 返回 R（幂等优先）；新结果用新 key |
| 不同 K、同 C | 新结果 R2；`replayed=false`；旧 R 保留（D-02） |
| 并发同 K | 唯一约束/锁保证一行；另一请求等待后返回 R 或 409；不产生第二行 |
| 事务失败 | 不留下 key/结果；同 K 可重试 |

**事务/锁：**

1. 校验 `Idempotency-Key` 8–128；缺失/非法→422。
2. `pg_advisory_xact_lock(hashtext('comparison:'||cid))` 串行化同一比较的写操作（CMP-04/05/06/07 共用）。
3. 查 `(created_by, key)`：
   - 存在且 request_hash 匹配 → 返回现有结果 `replayed=true`；
   - 存在但 hash 不匹配 → 409；
   - 不存在 → 读输入、生成、插入。
4. `REPEATABLE READ` 事务内读取 M02/M04/M09 与维度；插入结果；提交。
5. 插入唯一冲突：回滚到 savepoint，重查并返回现有结果。
6. 锁等待超时（可选 `lock_timeout`）→ 409 `STATE_ILLEGAL`。

**为什么不用 I3（指纹含 key）：** 同键不同输入会生成新结果，无法识别“同键不同参数”；不满足严格幂等。  
**为什么不用 I4（取消 key）：** 违反 ERROR_CODE/OpenAPI，重试可能重复结果。

**依据：** OpenAPI `:2119-2141`；ERROR_CODE `:78`；D-02 `总纲:426`；阶段四 results `:658-674`（无幂等字段）。

---

## 4. 比较生命周期与数据一致性

### 4.1 创建与快照生成

```text
CMP-02 创建方案
  └ 插入 comparison_plans
  └ 插入默认 comparison_dimensions（source=default, sort 1..3）
  └ 插入 comparison_plan_properties（显式 property_ids，同 plan）
  └ 不生成 result

CMP-04 维度替换 / CMP-05 加房源 / CMP-06 移除房源
  └ 只改配置；不生成 result；CMP-04 实际变化 bump plan.updated_at

CMP-07 生成
  └ 校验 key / 锁 / 幂等
  └ 校验 comparison_plan_properties >= 2
  └ 读 active requirements（M02）
  └ 读 effective_values（M04，非 excluded）
  └ 读 open issue count（M09，tracking）
  └ 读 dimensions/plan properties（M10 自己）
  └ 对齐（item_code 精确 + 条件行）
  └ 计算 info_status / match_status / source_status / display
  └ 写 input_fingerprint + snapshot + snapshot_version=1
  └ INSERT comparison_results（不更新旧结果）
```

### 4.2 哪些变化必须触发 stale

| 变化 | stale_reason | 机制 |
|---|---|---|
| 需求新增/修改/暂搁/删除 | `requirement_changed` | active ID 集合变化或 updated_at > created_at |
| 信息项确认/修改/排除/恢复 | `item_changed` | 非 excluded count 变化或 max(updated_at) > created_at |
| 信息项进入/离开 recheck | `item_changed` | updated_at bump |
| 差异开启/解决 | `item_changed` | M04 C-2 修复后 updated_at bump；max 捕获 |
| 来源删除/来源实质修改 | `item_changed` | M04 C-2 修复后 updated_at bump；source_status 进入新结果 |
| 新信息项（pending/confirmed） | `item_changed` | 非 excluded count 增加 |
| 维度配置变化（name/item_code/note/source/顺序） | `dimension_changed` | plan.updated_at > created_at |

**固定顺序：** `stale_reason` 按 `requirement_changed` → `item_changed` → `dimension_changed` 返回，便于前端/测试稳定。  
**快照属性：** stale 计算使用**结果快照中的 columns/property_ids**，不是当前 `comparison_plan_properties`；移除房源不会改变旧结果的 stale 口径。

### 4.3 哪些变化不应触发 stale

| 变化 | 理由 |
|---|---|
| 房源 name/status 变化 | 历史快照保留当时列名；status 只影响“新比较默认选择”，不改变事实值 |
| 比较方案加/减房源 | 旧结果的 columns 是历史快照；新结果才使用新集合 |
| 开放问题新增/解决/关闭 | A3/F-15 不包含 issue；`open_issue_count` 仅参考 |
| 仅新增同值证据且 `source_status`/值/状态/差异均不变 | 不改变有效值/状态；旧快照的 evidence_count 是生成时快照；Alpha 不因“仅同值证据增加”制造噪声 |
| 已 excluded 项的后续变化 | 不进入比较；count/max 只看非 excluded |
| 比较摘要生成/失败（P1） | 摘要不改快照；P1 暂缓 |
| 房源材料/合同正文变化但未影响档案 | M10 只读档案有效值，不读材料正文 |

### 4.4 stale 后重新计算

- 用户重新生成 = CMP-07 新请求、新 key；生成**新结果**，不覆盖/不修改旧结果。
- 旧结果保留 `stale=true` + reasons；新结果 `created_at` 更新，`stale=false`（生成时）。
- 不提供“刷新旧结果”接口；不 PATCH `comparison_results.snapshot`。
- `comparison_results` 只 INSERT；`stale_at/stale_reason` 列保留但应用不写。

### 4.5 历史比较结果

- `CMP-08` 结果列表按 `created_at DESC` 返回全部历史。
- 旧结果永久保留（除非计划/演示数据被删除；本模块无删除 API）。
- 快照含当时的 requirements/dimensions/columns/rows/open_issue_count；后续输入变化不改旧快照。
- 计划/账户删除生命周期不在本期 P0；如未来实现，另立级联规则。

### 4.6 并发、重复请求、事务失败、幂等冲突

| 场景 | 处理 |
|---|---|
| 并发 CMP-04 / CMP-05 / CMP-06 / CMP-07 同一 comparison | 统一 `pg_advisory_xact_lock(hashtext('comparison:'||cid))` 串行；锁等待超时→409 `STATE_ILLEGAL` |
| 并发 CMP-07 不同 key | 串行；各自生成新结果；都成功；旧结果保留 |
| 并发 CMP-07 同 key | 唯一 `(created_by,key)`；一个插入，另一个 savepoint 捕获冲突后重查，返回同一结果 `replayed=true`；不产生第二行 |
| 同 key 不同 comparison | `request_hash` 不匹配 → 409 `STATE_ILLEGAL` |
| 生成过程中维度/房源变化 | 同一 comparison 锁串行；生成读到的是锁内一致配置；REPEATABLE READ 保证多表读取一致 |
| 生成事务失败（DB/断言） | 整体回滚；无 result；无幂等记录；同 key 可重试 |
| 生成后客户端超时重试同 key | 返回已有结果 `replayed=true`；不重复生成 |
| 生成后客户端想用新输入 | 新 key；新结果；旧结果不动 |
| 锁等待超时 | 409（可用 `statement_timeout`/`lock_timeout`）；不部分写入 |

**REPEATABLE READ 锁序注意：** PostgreSQL 的快照在事务首个查询建立；advisory lock 必须是首个语句，且不能复用锁等待前的旧快照。实现上建议用会话级 advisory lock 后再 `BEGIN ISOLATION LEVEL REPEATABLE READ`，或使用 `SERIALIZABLE`＋序列化失败重试；同键唯一约束是最终兜底。此为实现细节，不改变 API 语义。

### 4.7 版本字段/时间戳/机制

| 对象 | 机制 | 用途 |
|---|---|---|
| `comparison_plans.updated_at` | CMP-04 实际变化 bump | 维度 stale |
| `comparison_results.created_at` | 生成时间 | stale 比较基准 |
| `comparison_results.snapshot_version` | 1 | 快照结构兼容 |
| `comparison_results.input_fingerprint` | SHA-256(canonical input state) | 追溯/完整性；不作为唯一 stale 机制 |
| `comparison_results.idempotency_key` / `request_hash` | 唯一 + 哈希 | CMP-07 幂等 |
| `requirements.updated_at` | M02 现有 | 需求 stale |
| `information_items.updated_at` | M04 现有 + C-2 修复 | 信息项 stale |
| `information_items.version` | 现有乐观锁 | 不用于 M10 stale；不因差异开启随意 bump |
| `comparison_dimensions.updated_at` | **不新增**（S1） | 用 plan.updated_at 替代 |
| `stale_at/stale_reason` | 保留列、停写 | 兼容阶段四；不参与读取派生 |

### 4.8 M04 `updated_at` 是否覆盖实际业务事件（专项复核）

| M04 事件 | 是否 bump `item.updated_at` | 是否应触发 M10 stale | 结论 |
|---|---|---|---|
| 确认/修改后确认 | 是 `items_service.py:154-155` | 是 | 覆盖 |
| 排除/恢复 | 是 `:367-368,399-400` | 是（count 变化） | 覆盖 |
| 归档 Claim/替换确认 | 是 `:860-861` | 是 | 覆盖 |
| 差异解决 | 是 `difference_service.py:195-196` | 是 | 覆盖 |
| 差异开启（`register_conflict`） | **否** `difference_service.py:103-149` | 是（F-15“差异开启”） | **缺口，C-2 修复** |
| 差异开启（recheck `uncertain`） | **否** `recheck_service.py:118-125,515-533` | 是 | **缺口，C-2 修复** |
| recheck keep/adopt/split | 是 `recheck_service.py:303,334,362,408,651` | 是 | 覆盖 |
| 来源实质修改（confirmed→recheck/值变化） | 是 `recheck_service.py:303,334,362` | 是 | 覆盖 |
| 来源非实质修改 | 否 `_revised` | 否（无状态/值变化） | 正确不触发 |
| 材料删除：独占 pending 候选 | 是 `items_service.py:668-669` | 是 | 覆盖 |
| 材料删除：已确认项来源失效 | **否** `items_service.py:641-682`；`retire_material_sources:684-706` | 是（source_status/evidence 变化） | **缺口，C-2 修复** |
| 新增材料断言（无冲突） | 否 `items_service.py:503-541` | 建议否（仅证据） | 决策项；默认不触发 |

**修复方案（C-2）：**

- 新增内部 helper `touch_item_for_comparison(item, now)`：`item.updated_at = now`；**不** bump `version`（避免差异开启导致用户操作 409）。
- `_open_difference` 在 `created=True` 时调用。
- `apply_material_deletion` 对所有有断言被 retire 的非 excluded item 调用（即使 confirmed/excluded 也更新；M10 count 只看非 excluded，excluded 更新无害）。
- `add_material_assertion`：在新增断言前后比较该 item 的聚合 `source_status`；若变化（如 unavailable→available、partial_deleted→available）则 bump `updated_at`；若仅同值证据且 `source_status` 不变，则不 bump（P-4）。
- 测试：差异开启、uncertain、材料删除已确认来源、来源状态由无效变可用、差异解决、确认、仅同值且来源状态不变；M10 CMP-09 stale 验证。
- **不在 M10 侧用 `max(difference.created_at)` 或实时重算补偿**；M04 是变化信号的所有者。

---

## 5. CMP-01～09 技术契约

### 5.0 通用约定

- 前缀 `/api/v1`；认证 Cookie；写请求 `X-CSRF-Token`；归属链 404 `OVERREACH`（不暴露存在性）。
- 错误包络 `{code,message,details?,request_id}`；`VALIDATION_FAILED` 422、`STATE_ILLEGAL` 409、`OVERREACH` 404、`INTERNAL_ERROR` 500。
- 分页：CMP-01/08 契约未要求分页；Alpha 返回全量（结果数小）。若后续需要，再加 `page/size`，本期不引入。
- M10 内部 service 只返回 DTO，不把 ORM 暴露给 API 层之外。
- **归属校验：** plan_id/cid 使用 M02 `PlanQuery.owned_summary`；房源使用 M03 `PropertyQuery`；M10 不直接 join `rental_plans`。
- 时间：DB `timestamptz`；API 返回 +08:00 ISO（与现有模块一致）。

**DTO：**

```text
ComparisonPlan { id, plan_id, name, dimensions: ComparisonDimension[], property_ids: uuid[] }
ComparisonDimension { name, item_code?, note?, source: default|custom, sort_order }
ResultDTO { id, comparison_id, created_at, stale, stale_reason[],
            columns: [{property_id,property_name}],
            rows: [{dimension, condition_label?, cells: ResultCell[]}],
            open_issue_count }
ResultCell { property_id, info_status, match_status?, value, value_display,
             source_item_id?, source_status, evidence_count }
```

> **P-3 冻结：** ResultCell/ResultDTO 不含 `confirm_status`；recheck 通过 `info_status`＋`value_display` 表达。  
> **P-2 冻结：** 多值歧义 cell 的 API 形态仍是单个 ResultCell；snapshot 内部 `candidates` 保留全部候选值与来源。

### 5.1 CMP-01 `GET /plans/{plan_id}/comparisons`

| 项 | 内容 |
|---|---|
| 用途 | F09 方案列表；进入已有方案 |
| 请求 | path `plan_id`；无 body |
| 响应 200 | `{items: ComparisonPlan[]}`，按 `created_at DESC`；每个 plan 含 dimensions/property_ids |
| 错误 | 404 `OVERREACH`（计划不存在/不属于用户） |
| 事务 | 只读；不锁 |
| 幂等 | GET 天然幂等 |
| 表/索引 | `comparison_plans (plan_id,created_at DESC)`；dimensions/properties 按 plan 批量查 |
| 上游 | M01 当前用户；M02 `PlanQuery.owned_summary` |
| 性能 | 避免 N+1：一次取 plans，再按 plan_ids 批量取 dimensions/properties |

### 5.2 CMP-02 `POST /plans/{plan_id}/comparisons`

| 项 | 内容 |
|---|---|
| 用途 | 创建方案；写默认维度；可选初始房源 |
| 请求 | `{name: string(1-120), property_ids?: uuid[]}`；CSRF |
| 响应 201 | `ComparisonPlan`（含默认 dimensions/property_ids） |
| 错误 | 404 计划；422 名称为空/超长、property 跨计划/不存在、property_ids 重复 |
| 事务 | 写事务；插入 plan＋默认 dims＋property links |
| 幂等 | 无 Idempotency-Key；重复 POST 会创建新方案（前端按钮锁；不承诺幂等） |
| 表/索引 | plans、dimensions、plan_properties；plan_id 索引 |
| 上游 | M02 `PlanQuery.owned_summary`；M03 `PropertyQuery`/房源归属；默认维度常量 |
| 规则 | `property_ids` 视为显式选择，允许 abandoned/signed；同计划校验；**第二轮：默认维度 2 项（租金/押金），见 §9.1** |

### 5.3 CMP-03 `GET /comparisons/{cid}`

| 项 | 内容 |
|---|---|
| 用途 | F09 配置态读取方案＋维度＋房源 |
| 请求 | path cid |
| 响应 200 | `ComparisonPlan` |
| 错误 | 404 `OVERREACH` |
| 事务 | 只读 |
| 幂等 | GET |
| 表/索引 | plans PK；dimensions (comparison_plan_id,sort_order)；plan_properties |
| 上游 | M02 `PlanQuery.owned_summary`（经 comparison_plan.plan_id） |

### 5.4 CMP-04 `PATCH /comparisons/{cid}`

| 项 | 内容 |
|---|---|
| 用途 | 维度整体替换（增删排序） |
| 请求 | `{dimensions: ComparisonDimension[]}`；CSRF |
| 响应 200 | `ComparisonPlan` |
| 错误 | 404；422 空名/重名/`source` 非法/`source=default` 但不在默认常量/超过长度；409 锁超时 |
| 事务 | 写；advisory lock per comparison；`SELECT plan FOR UPDATE`；delete/insert dimensions；实际变化才 bump plan.updated_at |
| 幂等 | 无 key；同一数组重复 PATCH 结果一致（自然幂等），无变化不 bump |
| 表/索引 | dimensions；plans.updated_at |
| 上游 | M02 `PlanQuery.owned_summary` |
| 规则 | `sort_order` 以数组顺序归一 1..n；`source=default` 仅允许默认常量完全匹配；用户新增 `source=custom`；`item_code` 可选；空数组允许（0 维度） |

### 5.5 CMP-05 `POST /comparisons/{cid}/properties`

| 项 | 内容 |
|---|---|
| 用途 | 加入参与房源 |
| 请求 | `{property_id: uuid}`；CSRF |
| 响应 200 | `ComparisonPlan` |
| 错误 | 404 方案/房源不存在或不属于用户；422 跨计划/重复 |
| 事务 | 写；advisory lock；insert plan_property；不 bump plan.updated_at |
| 幂等 | 重复 422（按契约）；不提供 key |
| 表/索引 | plan_properties PK (comparison_plan_id,property_id)；property_id 索引 |
| 上游 | M02 `PlanQuery.owned_summary`；M03 `PropertyQuery`/房源归属 |
| 规则 | 显式加入允许 abandoned/signed；不按 status 过滤 |

### 5.6 CMP-06 `DELETE /comparisons/{cid}/properties/{property_id}`

| 项 | 内容 |
|---|---|
| 用途 | 移除参与房源 |
| 请求 | path cid/pid；CSRF |
| 响应 204 | 无 body |
| 错误 | 404 方案/关联不存在/不属于用户 |
| 事务 | 写；advisory lock；delete plan_property；不 bump plan.updated_at |
| 幂等 | 按契约：关联不存在/不属于用户→404；重复 DELETE 仍 404；不提供 key |
| 表/索引 | plan_properties |
| 上游 | M02 `PlanQuery.owned_summary` |

### 5.7 CMP-07 `POST /comparisons/{cid}/generate`

| 项 | 内容 |
|---|---|
| 用途 | 生成不可变比较快照（同步） |
| 请求 | path cid；空 body；CSRF；`Idempotency-Key` 8–128 |
| 响应 200 | `ResultDTO` ＋ `{replayed: bool}`（顶层包装） |
| 错误 | 404；422 缺/非法 key、参与房源 <2、方案无属性/维度非法；409 同 key 不同比较/锁超时；500 快照不变量失败 |
| 事务 | 写；`REPEATABLE READ`；advisory lock per comparison；幂等查/插；读 M02/M04/M09；写 result |
| 幂等 | I1：同 key 同比较重放；同 key 不同比较 409；不同 key 新结果 |
| 表/索引 | results (comparison_plan_id,created_at DESC)、唯一 `(created_by,idempotency_key)` |
| 上游 | M02 `PlanQuery.owned_summary`＋`RequirementQuery.for_plan`；M04 `effective_values`＋`comparison_input_state`；M09 `open_count`；M03 房源 |
| 规则 | 至少 2 个 plan_properties；生成 rows/cells；`open_issue_count` 为 tracking 总数；不写旧结果；不生成摘要 |
| 快照 | `snapshot_version=1`；`input_fingerprint`；`stale_at/stale_reason` null；见 §5.10 |

### 5.8 CMP-08 `GET /comparisons/{cid}/results`

| 项 | 内容 |
|---|---|
| 用途 | F10 历史结果列表 |
| 请求 | path cid |
| 响应 200 | `{items:[{id,created_at,stale,stale_reason?}]}`，按 created_at DESC |
| 错误 | 404 |
| 事务 | 只读 |
| 幂等 | GET |
| 表/索引 | results (comparison_plan_id,created_at DESC) |
| 上游 | M02 `PlanQuery`/`for_plan`；M04 `comparison_input_state`；per result 计算 |
| 性能 | 每个 result 的 property 集合可能不同；Alpha 结果少，逐结果算；如多，按 property 集合批处理 |

### 5.9 CMP-09 `GET /results/{rid}`

| 项 | 内容 |
|---|---|
| 用途 | F10 结果详情（矩阵/卡片） |
| 请求 | path rid |
| 响应 200 | `ResultDTO`（含 stale/stale_reason） |
| 错误 | 404 |
| 事务 | 只读；不写 stale_at |
| 幂等 | GET |
| 表/索引 | results PK；snapshot JSON |
| 上游 | 同 CMP-08；快照不重查 M04/M07/M08 |
| 规则 | `stale` 读取派生；使用**快照中的 columns/property_ids**，不是当前 plan properties；`rows/columns/snapshot_version` 永不因 stale 改变；无 PATCH |

### 5.10 快照 v1 与 input_fingerprint

```json
{
  "version": 1,
  "requirements": [
    {"id":"...","dimension":"租金","item_code":"rent_monthly","kind":"hard",
     "operator":"lte","unit":"元/月","value_number":4500,"value_text":null,
     "importance":3,"updated_at":"..."}
  ],
  "dimensions": [
    {"name":"租金","item_code":"rent_monthly","note":null,"source":"default","sort_order":1}
  ],
  "properties": [
    {"id":"...","name":"徐汇两室","status":"considering"}
  ],
  "rows": [
    {"dimension": {...}, "condition_label": null, "condition_labels": [],
     "cells": [
      {"property_id":"...","info_status":"confirmed","match_status":"match",
       "value":4500,"value_display":"4500 元/月","source_item_id":"...",
       "source_status":"available","evidence_count":2}
    ]},
    {"dimension": {...}, "condition_label": "含  物业费", "condition_labels": ["含  物业费","含 物业费"],
     "cells": [
      {"property_id":"...","info_status":"no_info","match_status":"undetermined",
       "value":null,"value_display":"同一条件下存在 2 个信息项，无法确定唯一来源",
       "source_item_id":null,"source_status":"available","evidence_count":0,
       "candidates":[
         {"item_id":"...","condition_label":"含  物业费","value_number":180,"value_unit":"元/月",
          "source_status":"available","evidence_count":1,"updated_at":"..."},
         {"item_id":"...","condition_label":"含 物业费","value_number":200,"value_unit":"元/月",
          "source_status":"available","evidence_count":1,"updated_at":"..."}
       ]}
    ]}
  ],
  "open_issue_count": 1,
  "input_state": {
    "requirements": [{"id":"...","updated_at":"..."}],
    "items": {
      "<property_id>": {"count": 5, "max_updated_at": "..."}
    },
    "dimensions_updated_at": "..."
  }
}
```

- `input_fingerprint = sha256(canonical_json(input_state + dimensions))`，64 hex。
- `snapshot_version=1`；未来结构变更升 2，读取兼容。
- `stale_at/stale_reason` 不写入；`stale_reason` 由读取派生。
- **P-3 冻结：** snapshot/API 的 ResultCell 不含 `confirm_status`；M04 原始状态只在 M04 内部。
- **P-2 冻结：** `condition_labels` 保留同条件原文；多值歧义 cell 的 `candidates` 必须保留全部候选值/来源（按实际类型保留 `value_text/value_number/value_bool/value_unit`），API 只返回一个 cell 但 `value_display` 披露多候选。
- **归一示例澄清：** 上面的同键原文只体现空白数量差异；“含 物业费”与“含物业费”因内部空格不同，按 M07 `normalize_text` 是两个条件键，不合并、不共用同一行。

### 5.11 Migration 0014 内容

**表：**

1. `comparison_plans`
   - `id uuid PK default gen_random_uuid()`
   - `plan_id uuid NOT NULL FK rental_plans RESTRICT`
   - `name varchar(120) NOT NULL`
   - `created_by uuid NOT NULL FK users RESTRICT`
   - `created_at/updated_at timestamptz NOT NULL default now()`
   - index `(plan_id, created_at DESC)`
2. `comparison_plan_properties`
   - `comparison_plan_id uuid NOT NULL FK comparison_plans CASCADE`
   - `property_id uuid NOT NULL FK properties RESTRICT`
   - `added_at timestamptz NOT NULL default now()`
   - PK `(comparison_plan_id,property_id)`；index `(property_id)`
3. `comparison_dimensions`
   - `id uuid PK default gen_random_uuid()`
   - `comparison_plan_id uuid NOT NULL FK comparison_plans CASCADE`
   - `name varchar(120) NOT NULL`
   - `item_code varchar(64) NULL`
   - `note text NULL`
   - `source varchar(16) NOT NULL CHECK IN ('default','custom')`
   - `sort_order int NOT NULL CHECK >= 0`
   - `created_at timestamptz NOT NULL default now()`
   - index `(comparison_plan_id,sort_order)`
   - **不加 `updated_at`**（S1）
4. `comparison_results`
   - `id uuid PK default gen_random_uuid()`
   - `comparison_plan_id uuid NOT NULL FK comparison_plans CASCADE`
   - `created_by uuid NOT NULL FK users RESTRICT`
   - `input_fingerprint char(64) NOT NULL`
   - `snapshot jsonb NOT NULL CHECK jsonb_typeof(snapshot)='object'`
   - `snapshot_version smallint NOT NULL default 1`
   - `stale_at timestamptz NULL`
   - `stale_reason text NULL`
   - `idempotency_key varchar(128) NULL`
   - `request_hash char(64) NULL`
   - `created_at timestamptz NOT NULL default now()`
   - `CHECK (idempotency_key IS NULL) = (request_hash IS NULL)`
   - unique index `(created_by,idempotency_key) WHERE idempotency_key IS NOT NULL`
   - index `(comparison_plan_id, created_at DESC)`
5. `comparison_summaries`
   - `id uuid PK`
   - `result_id uuid NOT NULL FK comparison_results CASCADE`
   - `agent_job_id uuid NULL FK agent_jobs SET NULL`
   - `summary_text text NOT NULL`
   - `model varchar(80) NULL`
   - `prompt_version varchar(32) NULL`
   - `created_at timestamptz NOT NULL default now()`
   - index `(result_id,created_at DESC)`

**不属于 0014：**

- 不新增 `comparison_dimensions.updated_at`（S1）。
- 不修改现有表。
- 不写 seed/fixture。
- 列权限：如 app/migrator 双角色已存在，可 `GRANT SELECT,INSERT ON comparison_results TO app`、`GRANT UPDATE (stale_at,stale_reason) ...`；当前 Compose 单角色时记录为部署/测试待办，不把 TC-CMP-06 当作已满足。

### 5.12 错误码汇总

| 场景 | code | HTTP |
|---|---|---|
| 方案/结果不存在或不属于用户 | `OVERREACH` | 404 |
| 名称空/超长、维度空名/重名、source 非法、property 跨计划/重复、<2 房源、key 缺失/非法 | `VALIDATION_FAILED` | 422 |
| 同 key 不同比较、锁等待超时、并发状态冲突 | `STATE_ILLEGAL` | 409 |
| 快照不变量失败/DB 异常 | `INTERNAL_ERROR` | 500 |

---

## 6. 开发拆分与验收

**拆分原则：** 按契约稳定性与依赖顺序拆分，不按工作量平均。先让 M10-0 把跨模块目录/查询/stale 信号稳定下来，再做 M10-A 配置骨架，最后做 M10-B 生成规则；M10-C 是前端/集成，不占后端关键路径。

### 6.1 M10-0：跨模块前置（不写 M10 业务代码）

| 任务 | 内容 | 前置/归属 |
|---|---|---|
| C-1 目录 | **第二轮：正式目录 v1（3 码）＋显式 legacy 列表；不批量 12 码**；改 prompts/tests/Mock/ENUM 注释 | M04/M07/M11/M10；无迁移 |
| S-1a M03 PropertyQuery | `list_for_plan` 返回 id/name/status DTO；归属 404 | 成员 B |
| S-1b M02 PlanQuery | `owned_summary(plan_id,user_id) -> PlanSummary`；M10 所有 plan/cid 归属 | 成员 B |
| S-2 M09 IssueQuery | `open_count`（tracking，归属 404） | 项目负责人 |
| S-3 M04 comparison_input_state | 非 excluded items count + max(updated_at)；只读、归属校验 | 项目负责人 |
| C-2 M04 stale 修复 | 差异开启、来源删除 bump `updated_at`；不 bump version；测试 | 项目负责人 |
| 契约冻结 | 多条件 Row、`condition_labels`/`candidates`、默认维度 2 项、CMP-07 幂等、A3 维度来源；**不包含 confirm_status 字段** | 契约 owner |

**完成标准：** 目录一致；M02/M03/M09 查询可被 M10 调用；M04 stale 测试通过；契约/OpenAPI/Mock 同步文本已准备（不要求本轮改文档）。

### 6.2 M10-A：基础与配置

**范围：**

- 0014 5 表＋约束＋索引（按 §5.11）。
- `modules/comparison/{models,repo,schemas,api,service}.py` 骨架。
- CMP-01/03/04/05/06；CMP-02（默认维度）。
- CMP-08/09 读取骨架（需求/信息项/维度 stale；不生成）。
- 默认维度常量（2 项：rent_monthly/deposit_amount）。
- 测试：CMP-01/03/04/05/06/02、404/422、排序、source 校验、快照不可变（代码层）、stale 三类（mock 数据）。

**前置：** C-1、S-1a/S-1b、C-2/S-3（stale）、0014 技术口径（S1/I1）。

**交付物：** 可创建/配置/读取比较方案。**CMP-07 路由在 M10-B 才注册**；M10-A 不暴露 generate，避免半成品。

**验收：** 维度增删排序持久；加入/移除房源同计划校验；方案列表/详情归属 404；默认维度正确；stale 需求/信息项/维度在 mock 数据下正确；快照不可变代码路径不存在。

### 6.3 M10-B：生成与规则

**范围：**

- CMP-07 生成：REPEATABLE READ、advisory lock、幂等、≥2 房源。
- 快照 v1：requirements/dimensions/properties/rows/cells/open_issue_count/input_state。
- 多条件行（Row.condition_label）＋ `condition_labels`/`candidates`（P-2）。
- recheck 映射（P-3：不新增 confirm_status 字段）。
- match 规则（hard-only、operator 归一、unit 检查、多需求合并）。
- M09 open count。
- stale 全量：需求/信息项/维度；不写 stale_at。
- 测试：TC-CMP-01～07 + 多条件/recheck/match/幂等/并发/stale。

**前置：** M10-A；C-1/C-2/S-2/S-3；契约冻结（§3）。

**交付物：** F10 可用的 ResultDTO；历史结果；stale；幂等。

**验收：** TC-CMP-01～07 全通过；多条件不折叠；recheck 不误判 confirmed；hard/preference 规则；未知 operator/unit→undetermined；同键重放/不同键新结果/并发同键不重复；快照不可变；stale 三类正确。

### 6.4 M10-C：前端与集成（非用户负责）

**范围：**

- F09 配置态、F10 结果态（桌面矩阵/移动卡片）。
- Mock→真实 API；`VITE_USE_MOCK`。
- 演示种子使用 canonical codes/默认维度。
- 端到端：创建方案→默认维度→选房→生成→stale→重算→历史。
- 移动 375px 验收。

**前置：** M10-B API 稳定；契约/OpenAPI/Mock 同步。

**交付物：** 可演示的前端；联调记录。

**验收：** 主流程可走通；过期徽标/原因；多条件/ recheck 展示；无评分/排名/推荐；普通用户越权 404。

### 6.5 测试矩阵

| 类别 | 用例 |
|---|---|
| TC-CMP-01～07 | 现有测试方案：生成、<2、跨计划、维度排序、stale、快照不可变、重跑不覆盖 |
| 新增 P0 | **默认维度 2 项（rent_monthly/deposit_amount）**；多条件行/无条件/缺失/同条件多值；多值 cell 的 snapshot `candidates` 保留全部候选值与来源；recheck 有/无差异；hard match/mismatch/undetermined；preference null；operator 别名/未知；unit 不一致；多 hard 合并；source unavailable；**ResultCell 不含 confirm_status** |
| stale | 需求新增/修改/暂搁/删除；信息项确认/排除/恢复/差异开启/解决/recheck/来源删除；维度 name/item_code/note/source/order；无变化 PATCH 不 stale；房源 status/name 不 stale；issue 不 stale；仅证据新增不 stale |
| 幂等/并发 | 首生成；同键重放；同键不同比较 409；不同键新结果；并发同键；事务失败重试；缺 key 422 |
| 权限/契约 | 404 归属；CSRF；快照不可变；ResultDTO/OpenAPI/Mock 字段一致；无评分/排名/推荐 |
| 跨模块 | M04 `updated_at` 修复；M03/M09 查询；C-1 目录；种子与默认维度对齐 |

### 6.6 粗略工作量与跨模块联调顺序

> 1 人日≈6 小时；不含部署/彩排/文档排版；不含等待；前端为单一人力线。

| 阶段 | 后端 | 测试 | 前端/集成 | 合计 |
|---|---:|---:|---:|---:|
| M10-0 跨模块前置 | 3–5 | 1 | — | 4–6 |
| M10-A 基础与配置 | 4–6 | 1–1.5 | — | 5–7.5 |
| M10-B 生成与规则 | 5–7 | 1.5–2 | — | 6.5–9 |
| M10-C 前端与集成 | — | 1–2 | 3–5 | 4–7 |
| **合计** | **12–18** | **4.5–6.5** | **3–5** | **19.5–29.5** |

**说明：** 该估算比第一轮“M10 13–20 人日”更宽，因为本轮把 C-1 目录、M10-0 跨模块前置和完整多条件/recheck/match 契约计入；实际排期按负责人确认的范围裁剪。

**跨模块联调顺序：**

```text
C-1 目录 → S-1/S-2/S-3 查询 → C-2 M04 stale 修复
  → 契约/OpenAPI/Mock 文本冻结
  → 0014 → M10-A（CMP-01/03/04/05/06＋读取骨架）
  → M10-B（CMP-07＋多条件/recheck/match/幂等）
  → M10-C（F09/F10＋种子/集成）
```

M12 A01/A05 可另行并行，不占用 M10 关键路径；A03/A04 等 0014 后再启动。

### 6.7 主要风险

| 风险 | 影响 | 缓解 |
|---|---|---|
| C-1 目录扩展改变 Agent 输出/测试 | M07/M11 回归 | 数据为空时一次改；保留 legacy 测试；显式映射 |
| 多条件 Row 契约扩展 | 前端/OpenAPI/Mock 同步 | 先冻结契约，再实现；快照 v1 包含 |
| recheck 语义（pending/difference） | 展示误导 | P-3：不暴露 confirm_status；`match_status=undetermined`；`value_display` 文案“待复核（参考值）” |
| match 误判 mismatch | 产品风险 | hard-only、未知→undetermined、单位不一致→undetermined、多需求保守合并 |
| M04 stale 修复范围 | 跨模块回归 | 集中 helper；测试清单；不 bump version |
| 幂等并发 | 重复结果/冲突 | 唯一约束＋advisory lock＋REPEATABLE READ |
| DB 角色/列权限 | TC-CMP-06 不能按真实角色验收 | 部署建角色；或明确降级口径 |
| 前端 F09/F10 未实现 | 无法端到端演示 | M10-C 单列；Mock 先行；不占后端关键路径 |

---

## 7. M10 Alpha 冻结决策摘要（原五组）

> P-1～P-4 已由产品负责人冻结；本节不再列“待产品确认”。第一轮/第二轮备选保留在 §9 作为审查依据。

| 组 | 冻结结论 |
|---|---|
| G-1 目录与默认维度 | 正式目录 v1＝`rent_monthly/payment_terms/deposit_amount`；默认 2 项 `rent_monthly/deposit_amount`；`payment_terms` 可选不默认；`other_fees` 不默认；12 码不整体正式化；`rent_monthly` 不改名；`payment_terms`/`payment_cycle` 不合并 |
| G-2 多条件展示 | `condition_label` 内容对齐键（非稳定 ID）；`normalize_text`；不使用 `group_id` 跨房源；snapshot 保留 `condition_labels`＋全部 `candidates`；同条件多值→`no_info`＋display；不得任选/参与 hard 匹配 |
| G-3 recheck 展示 | `info_status`：有未决差异→`difference`，无→`pending`；`match_status=undetermined`；ResultCell/ResultDTO 不暴露 `confirm_status`；不新增第六值 |
| G-4 match 业务 | Alpha 只 hard 产出；多 hard 明确 mismatch 优先于 unknown；preference 只展示实际值、`match_status=null` |
| G-5 M04 stale 范围 | 来源删除→stale；仅新增同值且 `source_status` 不变的证据→不 stale；新增证据导致值/来源/状态/结论变化→stale；M04 提供信号，M10 不补偿 |

**技术默认（已确定，仍需 M10-0 验收）：** S1 `comparison_plans.updated_at`、I1 `idempotency_key/request_hash`、M02 PlanQuery、M03 PropertyQuery、M04 `comparison_input_state`、M09 `open_count`、M04 事件矩阵。

**未解决/需跨模块协调（非业务决策）：**

- C-1 正式目录 v1 的 owner/测试回归（M04/M07/M11）。
- C-2 M04 stale 修复 owner。
- S-1a M03 PropertyQuery owner（成员 B）。
- S-1b M02 PlanQuery owner（成员 B）。
- S-2/S-3 M09/M04 查询 owner（项目负责人）。
- 契约/OpenAPI/Mock 同步 owner（单一契约 owner）。
- DB app/migrator 角色与 TC-CMP-06 验收口径（部署/测试）。
- 前端 F09/F10（前端 owner；用户不承担）。

---

## 8. 推荐下一步

1. **P-1～P-4 已冻结，无需再确认**；按 §9.7 的最终口径进入 M10-0。
2. **M10-0 顺序：** W-0.1 目录 v1 → W-0.3 PropertyQuery → W-0.4 PlanQuery → W-0.7 契约 → W-0.2/W-0.5 stale 信号；W-0.6 open_count 在 CMP-07 前；W-0.8 在验收前闭环。
3. **M10-A**：0014＋CMP-01/03/04/05/06＋读取骨架；M10-A 不暴露 CMP-07。
4. M10-A 验收后做 **M10-B**：CMP-07/多条件/多值 candidates/recheck/match/幂等/stale；再做 M10-C 前端/集成。
5. M12 A01/A05 可按交接文档另行委派成员 B，不与 M10 关键路径混在一起；A03/A04 等 M10 0014 后再启动。

**本轮只更新方案 Markdown 文件；P-1～P-4 已冻结，未修改任何代码/文档（除本文件）/DB/Git。**

---

## 9. 第二轮评审与定向补充（2026-12-04）

> 本节保留第一轮/第二轮的分析与依据；P-1～P-4 已在本文件冻结，§9.7 为最终口径。与冻结规则冲突时以最终冻结摘要和 §9.7 为准。  
> 复核范围：G-1 canonical 目录、G-2 多条件、G-3 recheck/状态体系、G-4 match 边界、G-5 stale 事件矩阵、M10-0 验收门槛。  
> 本轮只更新本方案 Markdown；未改代码/测试/OpenAPI/DB/Git。

### 9.1 G-1 复核：12 码不是正式目录

#### 9.1.1 证据

| 事实 | 证据 |
|---|---|
| ENUM 的 12 个 code 明确写“初始示例（不是闭集）” | `ENUM_DICTIONARY_V1.md:81` |
| 代码中唯一写“confirmed formal entries”的目录只有 2 个 code：`rent_monthly`、`payment_terms` | `backend/app/domain/constants.py:1-35` |
| Mock/Fixture 使用 `rent_amount/deposit_amount/other_fees` 等，但 Mock 不是业务规则 | `mock/fixtures/comparison_result.json:14,39,64`；`mock/fixtures/requirements_list.json:15,66` |
| M07 `ClaimAligner` 只做 exact code/name/condition 匹配，不做模糊 | `backend/app/modules/extraction/alignment.py:154-159,290-294` |
| M07 提取上下文目录 = 正式目录＋已有自定义项；正式目录只有 2 项时，提示词只列这 2 项（＋已有自定义） | `backend/app/modules/archive/context.py:105-107` |
| M11 沟通/看房提示词只注入 `FORMAL_ITEM_CATALOG` | `agent/commitments.py:226`；`agent/organize.py:162` |
| M04 手工创建/归档 Claim 接受任意 `item_code`（开放目录） | `items_service.py:78,882` |
| 当前开发库/测试库业务表为空：`information_items/source_assertions/requirements/extracted_claims/verification_items` 均 0 行 | 本轮只读查询（2026-12-04） |
| M08 十项是独立固定集合，C-3 禁止自动匹配 | `ENUM_DICTIONARY_V1.md:152`；`API_CONTRACT_V1.md:799` |

**结论（已由证据确定）：** ENUM 的 12 码是候选/示例，不是正式目录；代码中正式目录只有 2 码。**不能因为 Mock/ENUM 有 12 个 code 就直接采用为 canonical。**

#### 9.1.2 12 码逐项核对

> 下表 12 个 code 均**没有**在总纲/产品/需求中逐项冻结；“含义”只来自 ENUM 示例/名称，不是正式业务定义。API 契约示例、Mock、Fixture 也不是正式目录。唯一有代码级“confirmed formal entries”声明的是 `rent_monthly`、`payment_terms` 两项。

| code | 正式业务含义是否有依据 | 现有生产者 | 现有消费者 | 映射/风险 |
|---|---|---|---|---|
| `rent_amount` | ENUM 示例“租金”；Mock/需求 fixture 使用 | M04 手工/Claim 可写；M07 Agent 仅在目录出现时输出 | **M10 默认不采用（候选）**；M07 对齐 | 与正式 `rent_monthly`（月租金）疑似一对一，但**未正式确认**；不得自动映射 |
| `deposit_amount` | ENUM 示例“押金”；语义清楚 | 当前无正式目录项；M04 手工/Claim 可写 | **P-1：v1 正式＋默认维度** | 单值、适合比较；新增为正式核心 |
| `payment_cycle` | ENUM 示例“付款周期” | 当前无正式目录项；M04 手工/Claim 可写 | M10 若采用；M08 十项同码但独立 | 与正式 `payment_terms`（付款方式）**不是同一概念**；不得映射；两者可并存 |
| `other_fees` | ENUM 示例“其他费用” | 当前无正式目录项；M04 手工/Claim 可写 | M10 若采用 | **类别型/一对多**：同一房源可有多笔费用（物业费、网费），同一 `item_code` 无 `condition_label` 时会出现多个同类项，无法稳定单值对齐 |
| `lease_term` | ENUM 示例“租期” | 当前无正式目录项 | M10 若采用；M08 同码独立 | 单值文本；可后续正式化 |
| `handover_condition` | ENUM 示例“交付条件” | 当前无正式目录项 | M10 若采用；M08 `handover` 独立 | 与 M08 `handover` 语义相近但不同码；不自动映射 |
| `repair_liability` | ENUM 示例“维修责任” | 当前无正式目录项 | M10 若采用；M08 `repair` 独立 | 同上 |
| `usage_restriction` | ENUM 示例“使用限制” | 当前无正式目录项 | M10 若采用；M08 `usage_limit` 独立 | 同上 |
| `early_termination` | ENUM 示例“退租条件” | 当前无正式目录项 | M10 若采用；M08 `early_exit` 独立 | 同上 |
| `deposit_refund` | ENUM 示例“押金退还” | 当前无正式目录项 | M10 若采用；M08 同码独立 | 语义清楚；单值文本 |
| `layout` | ENUM 示例“户型” | 当前无正式目录项 | M10 若采用 | 单值文本；无 M08 对应 |
| `area` | ENUM 示例“面积” | 当前无正式目录项 | M10 若采用 | 单值数值；无 M08 对应 |

**一对多/多对一/无法映射：**

- `other_fees`：一个 code 可能对应多笔费用（一对多），没有聚合规则；不能作为默认单值维度。
- `rent_amount` ↔ `rent_monthly`：疑似一对一，但未正式确认；不能自动映射。
- `payment_terms` ↔ `payment_cycle`：付款方式 vs 付款周期，语义不同；不是映射关系，不能合并。
- M08 十项与档案目录：部分 code 字面相同（`payment_cycle/other_fees/lease_term/deposit_refund`），但 M08 是合同核验命名空间，C-3 禁止自动匹配；不能把同码当作已对齐。
- `handover_condition/repair_liability/usage_restriction/early_termination` 与 M08 `handover/repair/usage_limit/early_exit` 语义相近但不同码；不自动映射。
- `layout/area`：无 M08 对应，单值。

#### 9.1.3 3 项默认维度的数据来源与比较能力

第一轮默认 3 项（历史方案）为 `rent_amount/deposit_amount/other_fees`。复核：

| 默认维度 | 数据来源 | 比较能力 | 结论 |
|---|---|---|---|
| 租金 `rent_amount`（第一轮；P-1 用 `rent_monthly`） | 若改用正式 `rent_monthly`，Agent 可提取；若坚持 `rent_amount`，需先确认/更名 | 单值数值，可比较 | P-1 保留 `rent_monthly`；`rent_amount` 不作默认 |
| 押金 `deposit_amount` | 需新增正式目录项；M04/Agent 可生产 | 单值数值，可比较 | P-1 新增正式并作为默认 |
| 其他费用 `other_fees` | 需新增正式目录项；可有多笔费用 | **不稳定单值**；同 code 多个 item 时 M10 只能“无法对齐” | **不具备完整比较能力**；P-1 不作为默认 |

**结论（已由证据确定）：** 3 项默认维度中的 `other_fees` 不具备稳定的单值来源，不能作为默认维度；租金/押金具备单值比较能力，但租金 code 需先统一。**第二轮默认 2 项：`rent_monthly`（租金）＋`deposit_amount`（押金）；不使用 `rent_amount`/`other_fees` 作为默认。**

#### 9.1.4 P-1 冻结：先统一现有目录，再最小扩展

**P-1 冻结：不直接采用 12 码。最终规则：**

1. **正式目录 v1（最小核心）**：

| code | 名称 | category | nature | value_type | unit | 默认维度？ |
|---|---|---|---|---|---|---|
| `rent_monthly` | 月租金 | `cost` | `fact` | number | 元/月 | 是 |
| `payment_terms` | 付款方式 | `cost` | `fact` | text | — | 否（可选；不默认） |
| `deposit_amount` | 押金 | `cost` | `fact` | number | 元 | 是 |

   - `category/nature` 保留现有代码值（`cost/fact`），避免 M07/M11 提示词与测试的无关回归；产品展示可映射为中文类别。
   - `rent_monthly`、`payment_terms` 保留现有正式项；`deposit_amount` 新增正式项；三者均为单值可比较（payment_terms 为文本）。
   - `other_fees` **暂不进入正式目录**；作为候选/自定义 code，等“单值/聚合规则”明确后再正式化
2. **默认维度 v1（P-1 冻结）**：2 项——租金 `rent_monthly`、押金 `deposit_amount`。
   - `payment_terms` 是可选维度，不默认；默认 3 项（第三项 payment_terms）不属于本次冻结，未来变更需新决策。
3. **Mock/Fixture/ENUM 处理**：
   - Mock 比较 fixture 的默认维度 `rent_amount` 改为 `rent_monthly`（或保留为“候选示例”，不进入默认维度）；`items_mixed`/契约示例中的 `rent_amount` 同步改 `rent_monthly` 或标注候选。
   - 需求 fixture `rent_amount` 改为 `rent_monthly`；测试已大量使用 `rent_monthly`，改动较小。
   - ENUM 加注：“12 码为候选示例，不是正式目录；正式目录 v1 见 constants”。不删除 12 码示例（开放目录原则）。
4. **其余 11 个候选 code**（ENUM 12 码中除 `deposit_amount`）：不批量进入正式目录。每个 code 需补充：正式定义、生产者（M07/M04/seed）、消费者（M10/M04）、值类型/单位、测试；经产品确认后再逐个扩展。不能因 ENUM/Mock 有就自动正式化。
5. **历史数据**：本轮查询开发/测试库业务表均 0 行，无需迁移。若未来有旧数据，只做显式映射；`rent_amount→rent_monthly` 仅在产品确认后显式映射，`payment_terms→payment_cycle` **不映射**；未确认的旧 code 保留为 legacy/custom，M10 精确对齐不识别。
6. **不自动别名**：M10 不做 `rent_amount↔rent_monthly` 别名匹配；默认维度用哪个 code，就用哪个 code 精确对齐。否则会出现同 code 多项/错误匹配。

**v1 与现有 code/来源映射：**

| 来源/现有 code | v1 处理 | 说明 |
|---|---|---|
| `rent_monthly`（正式） | 保留 | 不改名；Mock/测试/默认维度统一用它 |
| `payment_terms`（正式） | 保留 | 付款方式；不与 `payment_cycle` 合并 |
| `deposit_amount`（Mock/候选） | 新增正式 | 单值数值；默认维度第二项 |
| `rent_amount`（Mock/契约示例/候选） | **不进入 v1** | 候选；Mock/需求 fixture 改 `rent_monthly`；不自动别名 |
| `payment_cycle`（ENUM/M08） | **不进入 v1** | M08 独立命名空间；档案如需付款周期，另立正式项 |
| `other_fees`（ENUM/Mock/M08） | **不进入 v1/默认** | 一对多，单值不稳定；保留为候选/自定义 |
| `repair_liability`/`usage_restriction`/`deposit_refund` 等 Mock 项 | 保留为自定义/候选 | 不批量正式化；不因 Mock 使用而进入 v1 |
| M08 十项 | 不变 | 独立命名空间；C-3 禁止自动匹配 |

**影响：**

- `FORMAL_ITEM_CATALOG` 从 2 码扩到 3 码（`rent_monthly/payment_terms/deposit_amount`）；M07/M11 提示词目录增加押金；测试新增 `deposit_amount`，保留 `rent_monthly`。
- Mock `comparison_result.json` 默认维度改 `rent_monthly`；需求 fixture 改 `rent_monthly`；ENUM 注释说明候选 vs 正式。
- 默认维度 2 项；`payment_terms` 为可选维度，不默认；默认 3 项不属于本次冻结。
- M08 十项不变；不做代码映射。
- 数据为空，无迁移；若未来有数据，显式映射。

**P-1 冻结（不再待产品确认）：**

- 正式目录 v1 固定为 `rent_monthly/payment_terms/deposit_amount`。
- 默认维度固定 2 项：`rent_monthly`、`deposit_amount`。
- `rent_monthly` 保留原 code，不改名；`payment_terms` 可选、不默认；`payment_terms` 与 `payment_cycle` 不合并。
- `other_fees` 不作为默认单值维度；保留候选/自定义。
- 其余 11 个候选 code 不因本次决策自动成为正式目录；后续扩展需新决策。

### 9.2 G-2 复核：多条件 `condition_label` 是否足够

#### 9.2.1 条件的稳定身份

- D-102 明确：条件是信息项属性，事项组不单独设对象；系统没有 Condition 实体/ID。`group_id` 是事项组标识，**不是跨房源的条件身份**：每个房源的多条件兄弟项可以有自己的 `group_id`，不能用来跨房源对齐条件。
- 可复用的对齐键是 `(item_code, normalize_text(condition_label))`。它是**内容键/对齐键，不是稳定 ID**：标签修改后键会变，旧快照保留旧标签。
  - `normalize_text` 已存在于 M07 对齐（`alignment.py:54-59`）：去首尾空白、连续空白折叠为一个普通空格、casefold；**内部空格保留**，因此“含 物业费”与“含物业费”不是同一键；
  - 不新增 Condition 表/ID；
  - `condition_label` 原样存入快照用于展示，归一键只用于分组。
- 如果 `condition_label` 为空：键为 `(item_code, "")`，即“无条件”行；与其他条件区分。仅含空白的标签订正为“无条件”，不另立条件。

#### 9.2.2 同维度多个条件

- 条件并集：对某 dimension 的 `item_code`，取参与房源中所有非 excluded 项的归一条件键；`("", ...)` 无条件行在前，其余按归一键升序。
- 每个 property × 条件键：
  - 0 项 → `no_info`；
  - 1 项 → 正常 cell；
  - >1 项 → **无法对齐**。
- 条件标签原文展示：同一归一键可能对应多个不同原文（如“含  物业费”/“含 物业费”，仅空白数量/大小写差异；有/无内部空格的“含 物业费”/“含物业费”是不同键，不合并）。**确定做法：** snapshot 内部保留该条件键下的 `condition_labels` 去重列表；API 只输出一个 `condition_label`（按 property 顺序、item id 升序取第一个原文）。这是内部 JSON 字段，不新增表/API 字段，也不改变对齐键；用于历史解释“当时合并了哪些原文”。
- 条件标签修改：
  - 旧结果快照保留旧 `condition_label`；不重写。
  - 条件变化属于 item 变化，M04 应 bump `updated_at`（若存在编辑路径；当前无直接编辑 API，未来编辑必须补）；旧结果 `item_changed` stale；新结果使用新标签。
  - 历史结果解释：行显示生成时标签；stale 后提示“输入已变化”；不把旧标签改写成新标签。

#### 9.2.3 “无法对齐”的准确判定

对某 row（dimension + condition key）和某 property：

1. 取该 property 的非 excluded 项中 `item_code` 等于 dimension.item_code，且 `normalize_text(condition_label)` 等于 row 条件键的项。
2. 0 项 → `info_status=no_info`，`source_item_id=null`，`value=null`，`value_display="—"`，`match_status=undetermined`（如有 hard 需求）或 null。
3. 1 项 → 正常 cell。
4. >1 项 → **无法对齐（P-2 冻结）**：
   - `info_status=no_info`（不伪造 confirmed/difference）；
   - `source_item_id=null`；
   - `value=null`；
   - `value_display` 明确说明存在多个候选值/歧义（如“同一条件下存在 N 个信息项，无法确定唯一来源”）；
   - `evidence_count=0`（API 单 cell；snapshot `candidates` 保留全部候选值/来源/evidence_count）；
   - `match_status=undetermined`（如有 hard 需求）；
   - snapshot 必须保留全部候选项的 `item_id`、值、`source_status`、`evidence_count`、`updated_at` 等必要信息；不得只保留一个展示值。
   - 不使用 `difference`：`difference` 是 M04 item 的未决差异状态，不是“重复项”状态；混用会误导。
5. 不以“值相同”为由任选一个：来源/基线/状态可能不同；M10 不做静默裁决。
6. 不做模糊/同义词/大小写以外的匹配；`normalize_text` 的 whitespace/casefold 是唯一归一（whitespace 仅指首尾空白与连续空白折叠，**不是删除内部空格**）。
7. **“可靠唯一有效值”的冻结定义：** 同一条件键下恰好 1 个非 excluded 项。>1 时即使其中只有一个 `confirmed`，也不静默取它（其他 pending/recheck/差异候选仍影响解释）；只有恰好 1 项才正常展示并参与匹配。

#### 9.2.4 结论（P-2 已冻结）

- `condition_label` **足够**作为展示与对齐键；不需要新增 Condition 实体/ID；`group_id` 不跨房源。
- snapshot 内部保留 `condition_labels` 列表（同一归一键的原文），API 显示一个；同条件多值→`no_info`＋明确 display；snapshot `candidates` 保留全部候选值/来源；条件修改→M04 bump＋旧结果 stale。
- **冻结：** 同条件多值按“无法对齐（no_info＋display）”处理，不任选、不参与 hard 匹配；API 只返回一个 cell，但必须披露多候选事实。

### 9.3 G-3 复核：recheck 与状态体系

#### 9.3.1 三个层次不能混

| 层次 | 来源 | 值 | 用途 |
|---|---|---|---|
| M04 原始确认状态 | `information_items.confirm_status` | pending/confirmed/recheck/excluded | 档案真实状态；由 M04 状态机维护 |
| ResultCell 派生信息状态 | M10 五值 | confirmed/pending/no_info/difference/not_applicable | 比较展示摘要；由 M10 派生 |
| `match_status` | M10 三值 | match/mismatch/undetermined | 需求匹配结论；与确认状态独立 |

`has_open_difference`、`source_status` 是另外两个独立维度（D-94），不得折叠进 `confirm_status` 或 `info_status`。

#### 9.3.2 派生映射（P-3 冻结）

| M04 `confirm_status`（内部） | `has_open_difference` | `info_status` | `match_status` | 展示 |
|---|---|---|---|---|
| confirmed | false | confirmed | 按 §9.4 | 正常值 |
| confirmed | true | difference | undetermined | “存在待处理差异” |
| pending | false（pending 无基线，理论无 open difference） | pending | undetermined（如有 hard） | “待确认” |
| recheck | true | difference | undetermined | “待复核（参考值：…）” |
| recheck | false | pending | undetermined | “待复核（参考值：…）” |
| 无项（无 source_item_id） | — | no_info | undetermined/null | “—” |
| excluded | — | 不进入 effective_values；不生成 cell | — | — |

`not_applicable` 仍不主动产出。**ResultCell/ResultDTO 不含 `confirm_status`；M04 原始状态只在 M04 内部/服务层使用。**

#### 9.3.3 是否破坏现有状态体系

- **不破坏。** `confirm_status` 是 M04 原始状态，M10 只读且不对外暴露；`info_status` 仍是五值派生；`match_status` 独立。
- P-3 冻结：不新增 `ResultCell.confirm_status`，不新增第六个 `info_status`，不重开 C6 五值枚举。
- **结论正确性：** A1 的 `info_status=pending`＋`match_status=undetermined` 已保证 recheck 不会被当作 confirmed，也不会支撑 match/mismatch；`value_display` 用“待复核（参考值）”披露，不依赖新字段。
- **展示限制：** 前端徽标只能显示 `pending`/`difference`；若未来需要独立“待复核”徽标，必须新立决策/新字段，不在本次冻结范围。

**结论（P-3 冻结）：** recheck 按 A1 映射；不暴露 `confirm_status`；不新增第六值；M08 recheck 与 M04 recheck 不混用。

### 9.4 G-4 复核：hard / preference 边界

#### 9.4.1 需求—单元格关联（不变）

1. `requirement.item_code` 非空且等于 item.item_code → 关联；
2. 否则 `requirement.item_code` 为空且 `normalize_text(dimension)` 等于 `normalize_text(dimension.name)` → 关联；
3. 多个 → ambiguous；
4. 0 → `match_status=null`；
5. 只使用 active requirements；不做模糊/近义/名称猜测。

#### 9.4.2 hard 条件完整规则

| 情况 | 结果 | 说明 |
|---|---|---|
| requirement 无 `value_number` 且无 `value_text` | `undetermined` | 无法解释，不猜 |
| item 无值（`value` 为空） | `undetermined` | 缺失信息不判不符合 |
| cell `info_status != confirmed` / `effective=false` | `undetermined` | pending/recheck/difference/no_info 不参与确定性匹配 |
| requirement 有 `value_number`，item 是文本 | `undetermined` | 类型不一致，不强制转换 |
| requirement 有 `value_text`，item 是数值 | `undetermined` | 同上 |
| operator 为空/未知/`in` | `undetermined` | `in` 无数组字段；`in` 不支持 |
| operator 为 `>=,<=,=,>,<` 或别名 `gte,lte,gt,lt,eq` | 归一后计算 | 别名仅归一，不改值 |
| operator `contains` | 仅文本；`undetermined`（数值） | 子串，不模糊 |
| 数值为 NaN/Infinity/不可量化 | `undetermined` | 4 位小数量化 |
| 单位都非空且不相等 | `undetermined` | 不换算；一方为空时按数值比较 |
| 文本 `=` | `normalize_text` 后精确 | 不模糊/不同义词 |
| 文本 `contains` | `normalize_text` 后子串 | 仅文本 |
| source_status=unavailable 但 `effective=true` | 仍计算 | D1：确认值可用，披露来源不可查证 |
| 多个 hard 需求 | 见下 | 同一维度共同作用 |

#### 9.4.3 多个 hard 需求的合并（第二轮修订）

第一轮建议“任一 unknown→undetermined”。第二轮改为：

1. 对同一 cell 关联的所有 hard requirements 逐条计算。
2. 如果**任一** hard 明确 `mismatch` → **`mismatch`**（已知失败不被其他 unknown 抵消）。
3. 否则，如果**任一** hard `undetermined` → `undetermined`。
4. 否则（全部 `match`）→ `match`。
5. preference 不参与：`match_status=null`，只展示实际值。

**为什么安全：**

- 如果 cell 有值且某 hard 条件明确失败，`mismatch` 是对该条件的确定结论；另一个条件未知不影响这个已知失败。
- 如果 cell 无值/非 effective，所有 hard 都是 unknown，不会产生 mismatch；符合“缺失信息不得判不符合”。
- 如果所有 hard 都未知，结果 undetermined；不猜。
- 多个条件行（多条件兄弟项）各自独立计算；同一组 hard requirements 对每个条件行适用。
- **条件级需求的限制：** `requirements` 没有 `condition_label` 字段；hard requirement 只能按 `item_code`/`dimension` 关联维度，不能表达“只对某个条件成立”。本期所有 hard requirements 对同一维度的所有条件行都适用；如果产品需要条件级需求，必须新增 `Requirement.condition_label`（新字段/新契约），不在本期 M10 内擅自实现。

#### 9.4.4 示例

| 场景 | 结果 |
|---|---|
| rent=4800, hard <=4500, hard >=3000 | mismatch（一个明确失败） |
| rent=4200, hard <=4500, hard >=3000 | match |
| rent=4800, hard <=4500, hard 单位不一致 | mismatch（明确失败优先） |
| rent=4200, hard <=4500, hard operator=in | undetermined（无失败，有未知） |
| rent pending, hard <=4500 | undetermined |
| preference 朝南, item 朝北 | `match_status=null`，展示“朝北” |

**结论（冻结）：** hard-only 不变；多 hard 采用“明确失败优先于未知”；偏好不产出 `match_status`，只展示实际值。若未来要偏好匹配，需新决策。

### 9.5 G-5 复核：stale 事件矩阵

#### 9.5.1 事件矩阵

> “是否触发”指 M10 的 `stale=true`；不是 M04 内部状态变化。  
> “信号所有者”是必须写入变化信号的模块；M10 只读。

| # | 事件 | 触发 stale？ | 信号所有者/机制 | M10 如何识别 | 备注 |
|---|---|---|---|---|---|
| 1 | 需求新增 | 是 `requirement_changed` | M02 `updated_at`＋active 集合 | 当前 active ID 集合 ≠ 快照 ID 集合 | 新需求改变匹配/列 |
| 2 | 需求修改（名称/内容/维度/kind/operator/value/unit/item_code） | 是 | M02 `updated_at` | 任一 current `updated_at > created_at` | 快照需求值变化 |
| 3 | 需求删除/软删 | 是 | M02 `updated_at`＋active 集合 | active ID 集合变化 | 删除后不在 `for_plan` |
| 4 | 需求暂搁/归档 | 是 | M02 `updated_at`＋active 集合 | active ID 集合变化 | shelved 不参与新比较 |
| 5 | 房源创建 | 否（对已有结果） | M03 | 旧结果 columns 不含；新结果才用 | 若加入比较，见 #7 |
| 6 | 房源字段修改（name/status/source/note） | **否** | M03 | 旧快照保留当时列名/状态；status 只影响新比较默认选择 | 不改变档案事实值 |
| 7 | 比较方案加/减房源 | **否** | M10 CMP-05/06 | 旧结果 columns 是历史快照；新结果使用新集合 | 不 bump plan.updated_at |
| 8 | 房源删除 | 本期 P0 不支持 | — | — | 若未来实现，另立级联/历史规则 |
| 9 | 信息项确认/修改后确认 | 是 `item_changed` | M04 `updated_at` | 非 excluded count/max | 现有 |
| 10 | 信息项排除/恢复 | 是 | M04 `updated_at`＋count | count 变化/max | 现有 |
| 11 | 差异开启 | 是 | M04 `updated_at`（C-2 修复） | max(updated_at) | 当前缺口；`register_conflict`/`_uncertain` |
| 12 | 差异关闭/解决 | 是 | M04 `updated_at` | max | 现有 |
| 13 | recheck 进入（来源修改） | 是 | M04 `updated_at` | max | 现有 |
| 14 | recheck keep/adopt/split/uncertain | 是 | M04 `updated_at` | max | uncertain 开差异需 C-2 |
| 15 | 材料删除导致来源失效 | 是 | M04 `updated_at`（C-2 修复） | max/source_status 进入新结果 | 已确认项当前不 bump，需修 |
| 16 | 证据新增（同值、无冲突、`source_status` 不变） | **否** | M04（不 bump） | count/max 不变 | 仅 evidence_count 变；见 §9.5.2 |
| 17 | 证据新增（不同值、开差异） | 是 | M04（差异开启 C-2） | max | 冲突必须开 difference |
| 18 | 证据新增/删除导致 `source_status` 变化（unavailable→available 等） | 是 | M04 `updated_at`（C-2；新增时比较前后 source_status） | max | 来源有效性变；不能只处理删除 |
| 19 | 条件标签修改（condition_label） | 是 | M04 `updated_at`（若有编辑路径） | max | 当前无直接编辑 API；未来编辑必须补 |
| 20 | 比较维度新增/修改/删除/重排 | 是 `dimension_changed` | M10 CMP-04 `plan.updated_at` | plan.updated_at > created_at | 无变化不 bump |
| 21 | 开放问题新增 | **否** | M09 | `open_issue_count` 仅参考；旧值保留 | A3/F-15 不含 issue |
| 22 | 开放问题关闭/重新打开 | **否** | M09 | 同上 | 不是比较结论输入 |
| 23 | M08 合同核验任务/十项变化 | **否** | M08 | M10 不读 M08 | 与 M04 recheck 不同 |
| 24 | 材料/沟通/看房原文变化但未影响档案 | **否** | M04/M06/M05 | M10 只读 effective_values | 不读正文 |
| 25 | 比较摘要生成/失败（P1） | **否** | M11/M10 | 摘要不改快照 | P1 暂缓 |
| 26 | 比较方案/结果被删除（演示重置） | 不在本期普通流程 | M12/迁移 | 结果不存在→404 | 演示重置另立 |

#### 9.5.2 “仅新增证据不触发 stale”为什么不会造成错误比较结论

比较结论只依赖四类输入：

1. `info_status`：来自 M04 `confirm_status`＋`has_open_difference`；
2. `match_status`：来自 hard requirement 与 effective value；
3. `source_status`：来自断言可用性；
4. `value`：来自有效值/基线。

`evidence_count` 是**追溯展示字段**，不参与上述任何推导。仅新增同值证据：

- 不改变 `confirm_status`（仍 confirmed/pending/recheck）；
- 不改变 `has_open_difference`（没有新差异）；
- 不改变 `source_status`（来源仍 available/partial）；
- 不改变 value；
- 只改变 evidence_count。

因此旧快照的 `info_status/match_status/source_status/value` 仍然正确；evidence_count 是“生成时快照”，不是结论。用户需要最新证据数时重新生成；这是快照语义，不是错误。
反例保护：

- 如果新增证据的值不同，M04 必须开 `difference`（否则是 M04 的 bug）；开差异 → `has_open_difference=true` → item.updated_at bump（C-2）→ stale；新结果 `info_status=difference`、`match_status=undetermined`。
- 如果新增证据导致来源全部失效/部分失效，或由失效变为可用（`source_status` 变化），M04 必须 bump（C-2）→ stale。
- 测试必须覆盖：同值且 source_status 不变不 stale；不同值开差异 stale；来源删除 stale；来源由 unavailable→available stale。

#### 9.5.3 结论（P-4 冻结）

- 事件矩阵已覆盖需求/房源/档案/来源/证据/维度/问题。
- 需要补的 M04 信号：差异开启、recheck uncertain、已确认来源删除、来源新增导致 `source_status` 变化、条件标签修改（若有编辑）。
- 不需要 M10 侧补偿；仍由 M04 负责 `updated_at`，M10 用 `count+max` 识别。
- **P-4 冻结：** 来源删除→stale；仅新增同值且 `source_status` 不变的证据→不 stale；新增证据导致有效值/来源有效性/信息状态/比较结论变化→stale；M04 提供信号，M10 不补偿。

### 9.6 M10-0 前置验收门槛（工作包）

> 这些工作包不写 M10 业务代码；按 §9.6.2 的分阶段门槛进入 M10-A/M10-B/验收，不要求全部 0.1～0.8 在 M10-A 前完成。  
> 每个工作包都必须有“输入契约、输出契约、验收测试、阻塞关系”。

| ID | 工作包 | 责任模块/owner | 输入 | 输出契约 | 验收测试 | 阻塞 |
|---|---|---|---|---|---|---|
| M10-0.1 | 正式目录 v1 统一 | M04/M07/M11＋产品；M10 消费 | 现有 `FORMAL_ITEM_CATALOG`（2 码）、ENUM 12 示例、Mock/Fixture、M08 十项、空数据 | `FORMAL_ITEM_CATALOG` v1（3 码：rent_monthly/payment_terms/deposit_amount）；默认维度 2 项（rent_monthly/deposit_amount）；M08 不变；显式 legacy 列表；不自动别名 | 目录唯一/字段完整；M07/M11 prompt 含 v1；M04 手工/Claim exact；Mock/Fixture 与 v1 一致；legacy code 可读；默认维度 code 在 v1 | CMP-02/CMP-07/种子 |
| M10-0.2 | M04 stale 信号修复 | M04 | 需求事件矩阵；现有写入路径 | `_open_difference`/`apply_material_deletion` bump `updated_at`；`add_material_assertion` 比较前后 `source_status`，变化则 bump（不 bump version）；同值且 source_status 不变不 bump | 差异开启/uncertain/来源删除→bump；来源新增导致 source_status 变化→bump；同值且 source_status 不变→不 bump；无变化→不 bump；M10 CMP-09 stale 集成 | M10-B stale |
| M10-0.3 | M03 `PropertyQuery` | M03（成员 B） | `properties` 表/归属 | `list_for_plan(db, plan_id, user_id) -> PropertySummary{id,name,status}`；404；只读 | 本计划/外计划/不存在；空列表；状态四值；不返回 ORM | CMP-01/02/05/07 |
| M10-0.4 | M02 `PlanQuery` | M02（成员 B） | `rental_plans`/归属 | `owned_summary(db, plan_id, user_id) -> PlanSummary{id,name}`；404；只读 | 本用户/他人/不存在；无 ORM；无写 | CMP-01～09 归属 |
| M10-0.5 | M04 `comparison_input_state` | M04 | 非 excluded items | `comparison_input_state(db, user, property_ids) -> PropertyItemState{property_id,count,max_updated_at}`；404；只读 | 新项/确认/排除/恢复/差异/recheck/来源删除的 count/max；excluded 变化不影响；空；归属 | CMP-08/09 stale |
| M10-0.6 | M09 `open_count` | M09 | `issues`/归属 | `open_count(db, property_id, user_id) -> int`（tracking only）；404；只读 | tracking/resolved/closed 计数；外计划 404；无 ORM | CMP-07 `open_issue_count` |
| M10-0.7 | OpenAPI/Schema/Mock/Fixture 同步 | 契约 owner＋前端 | DTO/契约/OpenAPI | `condition_label`、`condition_labels`/`candidates` 内部结构、默认维度、CMP-07 key/409、CMP-08 stale_reason?、ResultDTO；**ResultCell 不含 confirm_status**；Mock 修正 CMP-07 非 job | OpenAPI 结构校验；Pydantic 字段一致；Mock 通过 schema；CMP-07 manifest 不再写 job；默认维度 fixture 与 v1 一致；ResultCell 无 confirm_status | M10-B/前端 |
| M10-0.8 | DB 角色与 0014 验收条件 | 部署/测试＋M10 | 0014 设计；DB 角色 | **M10-A 产出 0014**；W-0.8 定义 0014 5 表/约束/索引/app-migrator 权限/测试库 0014 的验收清单与角色环境 | 空库 0013→0014；autogenerate 零差异；约束/索引实测；app 角色不能 UPDATE snapshot；migrator 可 DELETE；down 在空副本；健康 | TC-CMP-06/安全验收；M10-A 用单角色可先开发 |

#### 9.6.1 关键工作包的详细验收

**M10-0.1 目录统一：**

- 输入清单：`information_items.item_code`、`requirements.item_code`、`comparison_dimensions.item_code` 的 distinct 值（当前均为空）；`FORMAL_ITEM_CATALOG`；ENUM 12；Mock/Fixture；M08 十项。
- 输出：`catalog_v1` 常量（code/name/category/nature/value_type/unit）、`legacy_codes` 列表、默认维度常量、文档注释。
- 验收：
  - 所有 code 唯一、非空；默认维度 code 全部存在；
  - M07 `extract_material` prompt 含 v1；M11 commitments/organize 含 v1；
  - M04 manual/claim 可写 v1 与未知 code；M07 `ClaimAligner` exact 匹配 v1；
  - Mock/Fixture 不再出现与默认维度冲突的 code（或明确标注候选）；
  - `payment_terms` 与 `payment_cycle` 不混；`rent_monthly` 与 `rent_amount` 不自动别名；
  - 数据为空，无迁移；legacy code 原样可读；
  - 测试：目录单元测试、prompt 断言、M04/M07 对齐测试、默认维度测试。

**M10-0.2 M04 stale 修复：**

- 输入：事件矩阵 #11/#14/#15/#18/#19。
- 输出：内部 helper；差异开启/来源删除/来源新增导致 source_status 变化/条件修改 bump `updated_at`；不 bump version；同值且 source_status 不变不 bump。
- 验收：
  - `_open_difference` created → `updated_at` 增加；
  - `recheck uncertain` → 开差异 + bump；
  - `apply_material_deletion` 对已确认项来源删除 → bump；
  - `add_material_assertion` 使 source_status 变化（如 unavailable→available）→ bump；
  - 同值证据新增且 source_status 不变 → 不 bump；
  - 无变化 → 不 bump；
  - M10 `comparison_input_state` 的 count/max 与事件一致；
  - 现有 M04 测试全绿。
- 阻塞：M10-B/CMP-09 stale。

**M10-0.5 comparison_input_state：**

- 输入：property_ids；M04 归属校验。
- 输出：每个 property 非 excluded items 的 `count`、`max_updated_at`；空→0/null；404；只读。
- 验收：
  - 新项 count+1；排除 count-1；恢复 count+1；确认/差异/recheck bump max；来源删除 bump max；同值证据 count/max 不变；
  - excluded 项后续变化不影响（因为非 excluded 过滤）；
  - 跨用户/不存在 404；
  - 与 `effective_values` 过滤口径一致（非 excluded）。
- 阻塞：M10-B/CMP-08/09。

**M10-0.7 契约同步：**

- 输出：OpenAPI `ResultCell.condition_label`（不含 `confirm_status`）、`ResultDTO.rows[].condition_label?`、`condition_labels`/`candidates` internal snapshot、CMP-07 `Idempotency-Key`/409、CMP-08 `stale_reason?`、默认维度 fixture、Mock manifest；Schema 与 Pydantic 对齐。契约/Mock 中的 `rent_amount` 示例改为 `rent_monthly` 或明确标注“候选，不用于默认维度”。
- 验收：OpenAPI 结构校验；Pydantic 字段与 OpenAPI 一一对应；Mock fixture 通过 schema；CMP-07 manifest 不再写“job 结构”；默认维度 fixture 为 `rent_monthly/deposit_amount`；ResultCell 不含 `confirm_status`；前端类型生成/手写与 DTO 一致。
- 阻塞：M10-B 验收/前端。

**M10-0.8 DB 角色/0014：**

- 输出：0014 **验收清单**（由 M10-A 实施 up/down）；5 表；constraints/indexes；`idempotency_key/request_hash`；app/migrator 权限环境。
- 验收：
  - clean test DB 0013→0014；`alembic check`/autogenerate 零差异；
  - 表/约束/索引名不超长；FK 删除规则符合；
  - app 角色 SELECT/INSERT results；UPDATE 仅 stale_at/stale_reason；不能 UPDATE snapshot；
  - migrator 可 DELETE；A03/M12 重置可用；
  - down 在空副本可回退；有数据时不静默丢数据；
  - health 200。
- 阻塞：TC-CMP-06/安全验收；M10-A 单角色可先开发，但不能宣称 TC-CMP-06 通过。

#### 9.6.2 M10-0 分阶段门槛

| 阶段 | 必须通过 | 可并行/后置 | 说明 |
|---|---|---|---|
| M10-A 入口 | W-0.1（目录 v1/默认 2 项）、W-0.3、W-0.4、W-0.7；W-0.2/W-0.5（读取 skeleton 的 stale） | W-0.6（CMP-07 生成前）、W-0.8（验收前） | P-1～P-4 已冻结；M10-A 不注册 CMP-07；W-0.8 可在开发期并行 |
| M10-B 入口 | W-0.1、W-0.2、W-0.5、W-0.6、W-0.7 | W-0.8（验收前） | CMP-07 需要 open_count＋stale 信号＋契约；P-1～P-4 已冻结 |
| M10 验收 | W-0.8＋全量测试 | — | TC-CMP-06 必须用真实 app 角色或明确降级记录 |
| M10-C 前端 | M10-B API 稳定；W-0.7 前端类型/Mock | — | 前端 owner，不占后端关键路径 |

> P-1～P-4 已冻结，不再作为入口前置决策。W-0.7 不包含 `confirm_status`；多值 snapshot `candidates` 与 `condition_labels` 属于 P-2 实现。W-0.2 先实现差异开启修复，来源删除修复随 P-4 一并验收。

**M10-0 完成定义：**

- 无已知跨模块缺口（C-1/C-2/S-1a/S-1b/S-2/S-3）；
- OpenAPI/Schema/Mock/Fixture 文本一致（ResultCell 不含 `confirm_status`，含 P-2 的 `condition_labels`/`candidates` 内部结构）；
- 数据库角色/0014 在测试环境可复现；
- P-1～P-4 已冻结并作为实现输入；
- M10-A 可在 W-0.1/W-0.3/W-0.4/W-0.7 后启动；W-0.2/W-0.5 用于读取 skeleton 的 stale；W-0.6/W-0.8 不阻塞 M10-A 代码，分别阻塞 CMP-07 和 TC-CMP-06。

### 9.7 最终冻结结论（M10 Alpha）

#### 9.7.1 P-1～P-4 已冻结

| 决策 | 冻结内容 |
|---|---|
| **P-1** 目录/默认维度 | 正式目录 v1＝`rent_monthly/payment_terms/deposit_amount`；默认 2 项＝`rent_monthly/deposit_amount`；`payment_terms` 可选不默认；`other_fees` 不默认；12 码不整体正式化；`rent_monthly` 不改名；`payment_terms`/`payment_cycle` 不合并；历史数据不猜测映射 |
| **P-2** 多条件/多值 | 不新增 Condition 实体/ID；`condition_label` 内容对齐键；不使用 `group_id` 跨房源；`normalize_text`；snapshot 保留 `condition_labels`＋全部 `candidates`；同条件多值→`no_info`＋明确 display；不任选、不参与 hard 匹配；只有唯一可靠值才正常展示/匹配 |
| **P-3** recheck | ResultCell/ResultDTO 不暴露 `confirm_status`；M04 原始状态内部；五值 `info_status`＋独立 `match_status`；recheck 有差异→`difference`、无差异→`pending`、`match_status=undetermined`；不新增第六值；M08 recheck 不混用 |
| **P-4** stale | 有效来源删除→stale；仅新增同值证据且不改变有效值/状态/来源/结论→不 stale；新增证据导致任一变化→stale；差异/recheck 由 M04 提供信号；M10 不补偿 |

#### 9.7.2 本次范围内无待产品决策

- P-1～P-4 已全部冻结；G-4 的 hard/preference 边界由正式文档支撑；G-2/G-3/G-5 的结构结论已并入 P-2/P-3/P-4。
- 技术默认（S1/I1/M02/M03/M04/M09）已确定，仍需 M10-0 契约与测试验收，不属于产品待决。
- 若未来要改变（如默认 3 项、偏好匹配、暴露 confirm_status、other_fees 默认化），必须新立决策，不在本次范围。

#### 9.7.3 尚有技术阻塞（非产品决策）

- C-1 正式目录 v1 与 M07/M11/Mock/Fixture 回归。
- C-2 M04 stale 修复与事件测试。
- S-1a M03 PropertyQuery、S-1b M02 PlanQuery。
- S-2 M09 open_count、S-3 M04 comparison_input_state。
- OpenAPI/Schema/Mock/Fixture 同步（ResultCell 不含 `confirm_status`；P-2 `candidates` 内部结构）。
- DB app/migrator 角色与 0014/TC-CMP-06。
- 前端 F09/F10（前端 owner，不占后端关键路径）。

#### 9.7.4 推荐下一步

1. 进入 M10-0：依次执行 W-0.1（目录 v1）→W-0.3（PropertyQuery）→W-0.4（PlanQuery）→W-0.7（契约）→W-0.2/W-0.5（stale 信号）；W-0.6（open_count）在 CMP-07 前完成；W-0.8 在验收前闭环。
2. M10-A：0014＋CMP-01/03/04/05/06＋读取骨架；不注册 CMP-07。
3. M10-B：CMP-07/多条件/多值 candidates/recheck/match/幂等/stale；M10-C 前端/集成。
4. M12 A01/A05 可并行委派成员 B；A03/A04 等 0014 后再启动。

**最终判断：无阻断 M10-0 启动的实质性问题。** P-1～P-4 已冻结；W-0.1/W-0.3/W-0.4/W-0.7（及 W-0.2/W-0.5）可立即启动；W-0.6 在 CMP-07 前完成；W-0.8 的 DB 角色/TC-CMP-06 与开发并行，不阻塞 M10-A 代码，但必须在验收前闭环。

#### 9.7.5 全文一致性检查（2026-12-04）

| 检查项 | 结果 |
|---|---|
| 正式目录 | v1 固定 `rent_monthly/payment_terms/deposit_amount`；`rent_amount`/`other_fees`/`payment_cycle` 等仅作为历史候选/自定义，不再作为默认或正式 v1 |
| 默认维度 | 固定 2 项 `rent_monthly/deposit_amount`；`payment_terms` 可选不默认；默认 3 项明确标注“不属于本次冻结” |
| ResultDTO/ResultCell | 不含 `confirm_status`；recheck 只通过 `info_status`＋`value_display`；P-2 `condition_labels`/`candidates` 仅在 snapshot 内部；API 单 cell 用 `value_display` 披露多候选 |
| stale | 维度用 `comparison_plans.updated_at`；需求/信息项用 ID 集合＋非 excluded count/max；来源删除/差异/recheck/新增证据导致 source_status 变化由 M04 信号触发；仅同值且 source_status 不变不 stale；M10 不补偿 |
| 待决标记 | P-1～P-4 已冻结；全文“待产品确认/仍需产品”只出现在历史修订说明中，不再有开放项 |
| 历史段落 | 第一/第二轮备选保留，但均已标注“历史/被取代/不采用”；最终口径以本摘要与 §9.7 为准 |
| 剩余技术项 | W-0.8 DB 角色/TC-CMP-06 需在验收前闭环；不阻塞 M10-0/M10-A 启动 |

---

## 附录：关键证据索引

| 主题 | 证据 |
|---|---|
| M02 需求 | `backend/app/modules/planning/queries.py:21-48`；`planning/service.py:151,231`；`planning/repo.py:250-283` |
| M03 房源 | `property/service.py:22-29,57-72`；`property/schemas.py:47-64`；`property/repo.py:67-80` |
| M04 有效值 | `archive/items_service.py:449-487`；`item_schemas.py:310-319` |
| M04 stale 缺口 | `difference_service.py:103-149,195-196`；`recheck_service.py:118-125,303,334,362,408,515-533,651`；`items_service.py:154-155,367-368,399-400,641-706,860-861` |
| M09 问题 | `issue/service.py:154-165`；`issue/repo.py:146`；阶段五 `:131` |
| 目录不一致 | `app/domain/constants.py:20-35`；`archive/context.py:105-107`；`ENUM_DICTIONARY_V1.md:81`；`mock/fixtures/comparison_result.json:14,39,64`；`mock/fixtures/requirements_list.json:15,66` |
| 默认维度 | 总纲 `:427`；产品 `:434`；需求 `:704`；阶段一验收 `:88` |
| 多条件 | 总纲 `:459`；需求 `:469`；阶段三 `:191`；阶段四 `:88,94,285-320` |
| recheck | 总纲 `:450-451`；需求 `:466`；产品 `:430-432`；ENUM `:176-180`；M10 说明书 `:72-73` |
| match | ENUM `:181-183`；需求 `:708-737`；契约 `:288-294`；阶段四 `:200-208`；Mock `requirements_list.json:13-50` |
| stale | 契约 `:429,554-557`；阶段五 `:297-303`；阶段四 `:631,644-656`；页面 F10 `:44` |
| 幂等 | OpenAPI `:2119-2141`；ERROR_CODE `:78`；总纲 `:426`；阶段四 `:658-674` |
| 结果 DTO | 契约 `:421-433`；OpenAPI `:617-685` |
| 测试方案 | `docs/development/03_测试方案与用例.md:204-210` |
