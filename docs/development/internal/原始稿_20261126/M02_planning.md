# 模块开发说明书：M02 planning

> 上游依据：阶段二 §4.1；阶段五 §3.2、§4.3；阶段四 §3.2；契约 §2.2/§3.2–§3.3；需求 §4.2；总纲 D-01/D-11/D-17。

## 1. 定位与职责边界

- **负责**：租房计划 CRUD、需求增改删、暂搁、需求快照查询（供 view/comparison 读取）。
- **不负责**：房源本身（M03）；需求变化导致的"结果过期"判定由 M10 在读取时派生（A3），本模块**不写 stale 字段**。
- 计划生命周期（暂停/归档/结束）**未冻结，不实现**。

## 2. P0 功能与页面

| 功能 | 页面 |
|---|---|
| F-01 多计划管理 | F04 列表、F05 新建、F06 工作台 |
| F-02 需求管理 | F08（内嵌 R3） |

## 3. 数据对象与表

| 对象 | 表 | 要点 |
|---|---|---|
| RentalPlan | `rental_plans` | `user_id` 归属；无唯一约束（一用户多计划） |
| Requirement | `requirements` | `kind`(hard/preference)、`status`(active/shelved/deleted)、`importance`(1–3 可空)、软删 |

## 4. 本模块负责的 API

| ID | 端点 | 要点 |
|---|---|---|
| PLAN-01 | `GET /plans` | 返回 `requirement_count`/`property_count` 派生计数；区分 `is_demo` |
| PLAN-02 | `POST /plans` | 允许无需求、无房源 |
| PLAN-03 | `GET /plans/{id}` | 详情 |
| PLAN-04 | `PATCH /plans/{id}` | 名称/城市/区域/备注 |
| REQ-01 | `GET /plans/{id}/requirements` | 仅支持 `status=active` 或 `status=shelved` 过滤；`deleted` 为软删终态，不通过普通列表查询 |
| REQ-02 | `POST /plans/{id}/requirements` | 默认 `active` |
| REQ-03 | `PATCH /requirements/{rid}` | **暂搁 = `status=shelved`**；不提供恢复（Q-API-2 未定） |
| REQ-04 | `DELETE /requirements/{rid}` | **软删除**（`status=deleted` + `deleted_at`） |

## 5. 依赖与被依赖

- **依赖**：M01（归属校验）。
- **被依赖**：M03（房源属计划）、M05（清单读有效需求）、M10（需求快照）、M08（可选读需求语境）。

## 6. 代码结构与分层（A1：简单模块）

```
modules/planning/
  api.py        # 8 个路由
  service.py    # 计划/需求用例、暂搁与软删规则、计数派生
  repo.py       # 带 user_id 链的查询
  schemas.py    # PlanDTO / RequirementDTO / 入参
```

## 7. 关键流程与状态

- **计划创建**：名称必填（1–80）→ 建计划 → 可选补需求。
- **需求状态机**：`active ⇄ shelved`（仅单向暂搁，不可恢复）→ `deleted`（终态，软删）。
- **暂搁语义**：保留记录；`RequirementQuery.forChecklist/forComparison` 默认排除 `shelved` 与 `deleted`。
- **需求变更**：只影响"以后新生成的清单与比较"；不改写历史记录与既有快照。

## 8. 主要异常

| 场景 | 响应 |
|---|---|
| 计划不属于当前用户 | 404 `OVERREACH` |
| 名称空/超长 | 422 |
| 修改已删除需求 | 409 `STATE_ILLEGAL` |
| 需求 `importance` 越界 | 422 |
| 删除不存在的需求 | 404 |

## 9. 与其他模块协作

1. **对外提供**：`PlanService`、`RequirementQuery.forChecklist(property_id)`、`forComparison(plan_id)`（返回只读 DTO）。
2. **不向**其他模块暴露 ORM；跨模块只传 DTO。
3. **与 M10**：比较生成时读需求快照，本模块不感知比较。

## 10. 验收标准

- 一用户建 2 个计划，需求/房源互不串。
- 暂搁需求不出现在新清单与新比较；历史结果不变。
- 删除为软删（行仍在，`deleted_at` 非空）。
- 计数与列表一致。

## 11. 设计依据

阶段二 §4.1/§5.3；阶段五 §3.2/§4.3；阶段四 §3.2；需求 §3.2/§4.2；总纲 D-01/D-11/D-17；契约 §2.2、§3.2–§3.3。
