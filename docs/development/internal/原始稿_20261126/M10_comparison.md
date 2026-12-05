# 模块开发说明书：M10 comparison

> 上游依据：阶段二 §4.1；阶段五 §3.10、§4.10；阶段四 §3.9；契约 §2.10/§3.11、§4.9；需求 §3.8/§4.8；总纲 D-02/D-03/D-55/D-56；A3。

> 实现状态（2026-12-05）：CMP-01～09 已按 P-1～P-4 冻结规则实现并验收，本文已对齐最终实现。接口细则以契约 §4.9 为准，枚举以 ENUM §5.1/§11 为准，表结构以数据库设计说明书 §4.9 为准。

## 1. 定位与职责边界

- **负责**：比较方案与维度（增删排序）、参与房源、生成不可变快照、结果读取、**`stale` 读取时派生（A3）**。
- **不负责**：档案值与需求本体（只读）；评分/排名/推荐（**永不实现**）；摘要生成（P1，M11 `summarize_comparison`）。
- **快照一旦生成不可变**：不提供任何 PATCH 修改结果的接口。

## 2. P0 功能与页面

| 功能 | 页面 |
|---|---|
| F-13 多房源比较与自定义维度 | F09 配置态 |
| F-14 比较规则（信息状态 vs 匹配状态分离） | F10 结果态 |
| F-15 比较历史与过期提示 | F10（`stale` 徽标） |

## 3. 数据对象与表

| 对象 | 表 | 要点 |
|---|---|---|
| ComparisonPlan | `comparison_plans` | 属计划；`updated_at` 只在维度实际变化时更新，是维度过期的信号 |
| ComparisonDimension | `comparison_dimensions` | `sort_order` 按数组顺序归一为 1..n；`source`(default/custom)；不设 `updated_at` |
| ComparisonPlanProperty | `comparison_plan_properties` | 复合 PK；房源须同计划；`added_at` 记录加入顺序 |
| ComparisonResult | `comparison_results` | `snapshot` JSONB（不可变）；`snapshot_version=1`；`input_fingerprint`；`idempotency_key`/`request_hash`；`stale_at`/`stale_reason` 停写 |
| ComparisonSummary | `comparison_summaries` | 追加式；本期不生成 |

迁移：`0014_comparison` 创建五张表；`0015_comparison_idempotency` 为结果表增加幂等两列、成对 CHECK 与部分唯一索引。

## 4. 本模块负责的 API

| ID | 端点 | 要点 |
|---|---|---|
| CMP-01 | `GET /plans/{plan_id}/comparisons` | 方案列表 |
| CMP-02 | `POST /plans/{plan_id}/comparisons` | 名称＋可选房源；写入 2 项默认维度；房源顺序即请求顺序 |
| CMP-03 | `GET /comparisons/{cid}` | 方案＋维度 |
| CMP-04 | `PATCH /comparisons/{cid}` | **维度整体替换**；顺序以数组为准，`sort_order` 由服务端归一 |
| CMP-05 | `POST /comparisons/{cid}/properties` | 同计划校验；重复 422；追加到末尾 |
| CMP-06 | `DELETE /comparisons/{cid}/properties/{property_id}` | 补充接口（替代 DELETE+body） |
| CMP-07 | `POST /comparisons/{cid}/generate` | ≥2 房源；`Idempotency-Key` 必填；同步返回 `ResultDTO`＋`replayed` |
| CMP-08 | `GET /comparisons/{cid}/results` | 结果列表（含 `stale`） |
| CMP-09 | `GET /results/{rid}` | 详情（含 `stale` 与 `stale_reason`） |
| ~~CMP-10~~ | `POST /results/{rid}/summarize` | **P1 暂缓** |

## 5. 依赖与被依赖

- **依赖**：M02（`PlanQuery`、`RequirementQuery.for_plan`，只取生效需求）、M03（`PropertyQuery`，房源归属与 id/名称/状态）、M04（`effective_values`、`comparison_input_state`）、M09（`IssueQuery.open_count`）。M08 合同核验结果不参与比较。
- **被依赖**：无（终态展示）。

## 6. 代码结构与分层（A1：简单模块）

```
modules/comparison/
  api.py        # 9 个路由（含 1 个补充）
  schemas.py    # ComparisonPlanDTO / ResultDTO / GeneratedResultDTO / ResultCellDTO
  service.py    # 方案/维度/房源、生成与幂等、结果读取
  repo.py       # 5 张表的读写
  models.py     # 5 张表的 ORM
  snapshot.py   # 纯计算：条件对齐、单元格信息状态与匹配、快照 v1、input_fingerprint
  stale.py      # 读取时的 stale 派生
```

> 生成规则已独立为 `snapshot.py`（不访问数据库），对应 P-2/P-3 的冻结口径。

## 7. 关键流程与状态

**7.1 维度（P-1）**：新方案写入两项默认维度——租金 `rent_monthly`、押金 `deposit_amount`；`payment_terms` 是可选目录 code，不默认加入。用户可增删；`PATCH` 整体替换，服务端按数组顺序重排 `sort_order=1..n`；`source=default` 的 `(name,item_code)` 必须等于默认维度之一。只有维度实际变化才更新 `comparison_plans.updated_at`。不做权重/评分。

**7.2 生成（同步）**
`REPEATABLE READ` 事务内：取方案的 advisory lock 与方案行锁 → 按幂等键查已有结果 → 读生效需求（M02）、参与房源的有效值（M04）、未处理问题（M09）→ 对齐到维度 → 单元格取 `info_status`（五值）与 `match_status`（三值，仅在有对应硬性需求时）→ `INSERT comparison_results`（快照＋`snapshot_version=1`＋`input_fingerprint`）。任何失败整体回滚。
- **幂等**：`Idempotency-Key` 必填；`request_hash=sha256(用户, 比较方案)`。同一 Key 重放同一结果（`replayed=true`，输入变化也不重算）；同一 Key 用于其他比较方案 → 409。**重跑不覆盖**：换新 Key 生成时新增一条结果，旧结果不变。
- **多条件/多值（P-2）**：按 `condition_label` 经 M07 `normalize_text` 归一后的条件键分行（去首尾空白、折叠连续空白、casefold，**保留词语内部空格**）。同维度、同条件、同房源有多个信息项且无法确定唯一值时，单个 cell 用 `no_info`＋`undetermined`，`value_display` 说明多候选；全部候选只存快照内的 `candidates`，API 不返回、不任选。不新增 Condition 实体，不用 `group_id` 跨房源对齐。
- **并发**：同 Key 并发、或 CMP-04 与生成重叠时，事务冲突统一转为契约已有的 `409 STATE_ILLEGAL`，用同一个 Key 重试即可。

**7.3 stale（A3，读取时派生；P-4）**
结果详情与结果列表读取时，以 `result.created_at` 为基准比较三类信号：生效需求的集合与 `updated_at`（`requirement_changed`）、快照内历史参与房源的非 excluded 信息项数量与最大 `updated_at`（`item_changed`）、`comparison_plans.updated_at`（`dimension_changed`）。任一命中 → `stale=true`，并按固定顺序给出 `stale_reason`。**不写 `stale_at`、不改快照。**
来源删除的语义由 M04 的信号承担：已确认信息项的有效来源失效必须 stale；仅新增同值证据且来源状态不变不 stale；M10 不做补偿。房源改名/改状态、加减参与房源、问题数变化不触发 stale。

**7.4 信息状态映射（C6 五值保留；P-3）**
已确认无差异→`confirmed`；已确认有未决差异→`difference`；待确认→`pending`；无信息→`no_info`；`not_applicable` **保留枚举但 Alpha 不主动产出**（触发条件未定义）。
M04 待复核（recheck）不单独暴露：有未决差异→`difference`，无→`pending`，`value_display` 为「待复核（参考值：…）」，`match_status=undetermined`。ResultCell 不含 `confirm_status`，不新增第六个 `info_status`；M04 的待复核与 M08 合同核验的重核无关。

## 8. 主要异常

| 场景 | 响应 |
|---|---|
| 参与房源 <2 | 422（生成时） |
| 房源跨计划 | 422 |
| 维度名为空/重复 | 422 |
| 结果不存在 | 404 |
| 已放弃/已签约房源 | 服务端不按房源状态过滤，显式加入不报错；「默认不进入新比较」由 F09 选择列表执行 |
| 幂等键缺失或非法（CMP-07） | 422 |
| 同一幂等键用于其他比较方案、锁等待超时、并发冲突 | 409 |

## 9. 与其他模块协作

1. **只读** M02/M04/M09；不写任何业务表（除自己的 5 张）。
2. **与 M03**：只读取房源的 id/名称/状态，用于归属校验与列快照；不判断默认排除，不修改房源状态。
3. **与 M11**：摘要任务属 P1，本期不调用。
4. **前端契约**：`ResultDTO.rows[].cells[]` 固定字段，桌面矩阵与移动卡片同源。

## 10. 验收标准

- 维度可增删排序且顺序持久。
- 生成快照后，修改任何输入都不改变旧结果内容；`stale` 正确置 true 并给出原因。
- 少于 2 套房源、跨计划房源被拒。
- 结果中无评分/排名/推荐字段。
- `snapshot` 无法通过 API 或 app 角色 UPDATE（列权限）。

## 11. 设计依据

阶段二 §4.1；阶段五 §3.10/§4.10；阶段四 §3.9；需求 §3.8/§4.8；总纲 D-02/D-03/D-55/D-56；A3；契约 §2.10、§3.11、§4.9。
