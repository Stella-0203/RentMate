# 模块开发说明书：M03 property

> 上游依据：阶段二 §4.1；阶段五 §3.3、§4.4；阶段四 §3.3；契约 §2.3/§3.4；需求 §4.3。

## 1. 定位与职责边界

- **负责**：房源 CRUD、四态（仅用户可改）、房源归属、档案总览的**聚合计数**（数据来自 M04）。
- **不负责**：档案内容本身（M04）；房源状态**不因**上传/提取/看房自动改变。
- 房源识别信息（名称/渠道/链接）与业务事实（租金/押金等）分离：事实一律进 M04 的信息项。

## 2. P0 功能与页面

| 功能 | 页面 |
|---|---|
| F-03 房源管理 | F07 添加（Dialog）、F11 工作台外壳、F06 列表 |
| 档案总览入口 | F12（数据由 M04 提供，本模块提供聚合接口） |

## 3. 数据对象与表

| 对象 | 表 | 要点 |
|---|---|---|
| Property | `properties` | `plan_id` NOT NULL；`status` 四态默认 `to_learn`；`source_channel`/`source_url` 可空 |

## 4. 本模块负责的 API

| ID | 端点 | 要点 |
|---|---|---|
| PROP-01 | `GET /plans/{plan_id}/properties` | 含 `material_count`/`pending_item_count`/`open_issue_count` 派生计数 |
| PROP-02 | `POST /plans/{plan_id}/properties` | 轻量创建：仅名称必填 |
| PROP-03 | `GET /properties/{pid}` | 详情 |
| PROP-04 | `PATCH /properties/{pid}` | **含四态**；非法枚举 422 |
| PROP-05 | `GET /properties/{pid}/overview` | 四分区计数＋徽标汇总（M04）；`open_issue_count` 属 PropertyDTO，不在本聚合 DTO |

## 5. 依赖与被依赖

- **依赖**：M02（计划归属）、M01（用户归属）；PROP-05 调 M04 的 `ItemQuery`；PropertyDTO 派生计数调 M09 的 `IssueQuery`（`open_issue_count`）。
- **被依赖**：M04、M05、M06、M08、M09、M10（均以 property 为归属锚点）。

## 6. 代码结构与分层（A1：简单模块）

```
modules/property/
  api.py        # 5 个路由
  service.py    # CRUD、四态迁移（仅用户）、计数聚合
  repo.py       # properties
  schemas.py    # PropertyDTO / PropertyOverviewDTO
```

## 7. 关键流程与状态

- **创建**：名称必填 → `plan_id` 由路径决定 → 默认 `to_learn`。
- **四态**：`to_learn｜considering｜abandoned｜signed`，**唯一变更入口是 PROP-04**；系统任何自动流程不得修改。
- **默认排除**：`abandoned`/`signed` 默认不进入**新**比较（由 M10 读取时判断），历史结果不受影响。
- **PropertyDTO 派生计数**：列表/详情/创建/更新读取 M04 材料与待确认计数，以及 M09 仅 `tracking` 的未处理问题数；`open_issue_count` 不在 PropertyOverviewDTO 中。
- **PROP-05 聚合**：并发读 M04 分区计数；任一模块异常时降级返回已得部分并标 `partial=true`（待契约确认，见 §8）。

## 8. 主要异常

| 场景 | 响应 |
|---|---|
| 房源不属于当前用户 | 404 `OVERREACH` |
| 非法四态值 | 422 |
| 名称空 | 422 |
| 计划已不存在 | 404 |
| 聚合子查询失败 | 建议降级返回 `partial=true`（**契约未定义，待评审**） |

## 9. 与其他模块协作

1. **对外提供**：`PropertyService`、`PropertyAccess.require_property`、`PropertyQuery.list/get`。
2. **M04/M05/M06/M09** 通过 `PropertyAccess` 校验归属，不直接查 `properties` 表。
3. **PROP-05** 不实现业务逻辑，只汇总 M04/M09 的结果。

## 10. 验收标准

- 建 2 套房源，状态互不影响；状态变更只经 PROP-04。
- 上传/提取/看房**不改变**房源状态（跨模块测试）。
- 列表计数与详情一致。
- 越权 404。

## 11. 设计依据

阶段二 §4.1；阶段五 §3.3/§4.4；阶段四 §3.3.1；需求 §3.3/§4.3；契约 §2.3、§3.4。
