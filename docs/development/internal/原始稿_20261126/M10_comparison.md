# 模块开发说明书：M10 comparison

> 上游依据：阶段二 §4.1；阶段五 §3.10、§4.10；阶段四 §3.9；契约 §2.10/§3.11、§4.9；需求 §3.8/§4.8；总纲 D-02/D-03/D-55/D-56；A3。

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
| ComparisonPlan | `comparison_plans` | 属计划 |
| ComparisonDimension | `comparison_dimensions` | `sort_order` 连续；`source`(system/user) |
| ComparisonPlanProperty | `comparison_plan_properties` | 复合 PK；房源须同计划 |
| ComparisonResult | `comparison_results` | `snapshot` JSONB（不可变）；`created_at`；`stale_at` 停写 |
| ComparisonSummary | `comparison_summaries` | 追加式；本期不生成 |

## 4. 本模块负责的 API

| ID | 端点 | 要点 |
|---|---|---|
| CMP-01 | `GET /plans/{plan_id}/comparisons` | 方案列表 |
| CMP-02 | `POST /plans/{plan_id}/comparisons` | 名称＋可选房源 |
| CMP-03 | `GET /comparisons/{cid}` | 方案＋维度 |
| CMP-04 | `PATCH /comparisons/{cid}` | **维度整体替换**（含排序）；`sort_order` 由服务端归一 |
| CMP-05 | `POST /comparisons/{cid}/properties` | 同计划校验；重复 422 |
| CMP-06 | `DELETE /comparisons/{cid}/properties/{property_id}` | 补充接口（替代 DELETE+body） |
| CMP-07 | `POST /comparisons/{cid}/generate` | ≥2 房源；同步返回 `ResultDTO` |
| CMP-08 | `GET /comparisons/{cid}/results` | 结果列表（含 `stale`） |
| CMP-09 | `GET /results/{rid}` | 详情（含 `stale` 与 `stale_reason`） |
| ~~CMP-10~~ | `POST /results/{rid}/summarize` | **P1 暂缓** |

## 5. 依赖与被依赖

- **依赖**：M02（需求快照）、M03（房源归属与四态）、M04（`ItemQuery.effectiveValues`）、M09（未处理问题）。
- **被依赖**：无（终态展示）。

## 6. 代码结构与分层（A1：简单模块）

```
modules/comparison/
  api.py        # 9 个路由（含 1 个补充）
  service.py    # 方案/维度/房源、生成快照、stale 派生
  repo.py       # 5 张表
  schemas.py    # ComparisonPlanDTO / ResultDTO / CellDTO
```

> 生成逻辑含"对齐—取数—徽标—快照"四步，若规则继续增长可补 `domain.py`。

## 7. 关键流程与状态

**7.1 维度**：默认维度集（系统提供）＋用户增删；`PATCH` 整体替换；服务端按数组顺序重排 `sort_order=1..n`；不做权重/评分。

**7.2 生成（同步）**
`REPEATABLE READ` 事务内：读需求快照 → 读参与房源的有效值（M04）→ 读未处理问题（M09）→ 对齐到维度 → 单元格取 `info_status`（五值）与 `match_status`（三值，仅在有对应需求时）→ `INSERT comparison_results`（快照＋`snapshot_version=1`）。
**重跑不覆盖**：每次生成新增一条结果。

**7.3 stale（A3，读取时派生）**
`GET /results/{rid}` 时比较：相关 `requirements.updated_at`、参与房源 `information_items.updated_at`、`comparison_dimensions.updated_at` 与 `result.created_at`。任一更晚 → `stale=true`，并给出 `stale_reason`。**不写 `stale_at`、不改快照、不做迁移。**

**7.4 信息状态映射（C6 五值保留）**
已确认无差异→`confirmed`；已确认有未决差异→`difference`；待确认→`pending`；无信息→`no_info`；`not_applicable` **保留枚举但 Alpha 不主动产出**（触发条件未定义）。

## 8. 主要异常

| 场景 | 响应 |
|---|---|
| 参与房源 <2 | 422（生成时） |
| 房源跨计划 | 422 |
| 维度名为空/重复 | 422 |
| 结果不存在 | 404 |
| 已放弃/已签约房源 | 默认排除，需显式 `POST properties` 加入（不报错） |

## 9. 与其他模块协作

1. **只读** M02/M04/M09；不写任何业务表（除自己的 5 张）。
2. **与 M03**：仅读取 `status` 判断默认排除；不修改房源状态。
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
