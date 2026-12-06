# 模块开发说明书：M09 issue

> 上游依据：阶段二 §4.1；阶段五 §3.9、§4.8；阶段四 §3.7；契约 §2.8/§3.10；需求 §3.7/§4.7；总纲 D-41/D-49。

## 1. 定位与职责边界

- **负责**：问题创建、三态流转、依据关联（多态 link）、处理日志追加、未处理问题查询（供 M10/M08）。
- **不负责**：信息项状态（M04）；问题的自动发现（P1 `suggest_issues` 暂缓）。
- **关闭 ≠ 解决**：`closed_unresolved` 与 `resolved` 是不同状态，且任一状态都**不**自动确认或改变信息项。

## 2. P0 功能与页面

| 功能 | 页面 |
|---|---|
| F-12 问题管理 | F26 列表（三态分列）、F27 详情（行展开） |

## 3. 数据对象与表

| 对象 | 表 | 要点 |
|---|---|---|
| Issue | `issues` | `status` 三态；不强制关联已确认信息项 |
| IssueLink | `issue_links` | `target_type` 五值（信息项/材料/看房记录/条目/核对项） |
| IssueLog | `issue_logs` | 仅 INSERT |

## 4. 本模块负责的 API

| ID | 端点 | 要点 |
|---|---|---|
| ISSUE-01 | `GET /properties/{pid}/issues` | 支持 `status` 过滤；默认按"未处理优先"排序 |
| ISSUE-02 | `POST /properties/{pid}/issues` | 标题必填，描述可空 |
| ISSUE-03 | `GET /issues/{iid}` | 含 links 与 logs |
| ISSUE-04 | `PATCH /issues/{iid}` | 仅 `{status}` |
| ISSUE-05 | `POST /issues/{iid}/logs` | 追加日志 |
| ISSUE-06 | `POST /issues/{iid}/links` | 追加依据；重复关联 409 |

## 5. 依赖与被依赖

- **依赖**：M03（归属）。
- **被依赖**：M07（转问题/关联问题）、M10（未处理问题数）、M03（`PropertyDTO.open_issue_count`）、M08（预留，当前不直接依赖）。

## 6. 代码结构与分层（A1：简单模块）

```
modules/issue/
  api.py        # 6 个路由
  service.py    # 三态迁移、link 校验、日志追加
  repo.py       # issues / issue_links / issue_logs
  schemas.py    # IssueDTO / LinkDTO
```

## 7. 关键流程与状态

- **三态**：`tracking → resolved`、`tracking → closed_unresolved`；允许 `resolved ⇄ tracking`（用户重新打开）。
- **link**：校验 `target_id` 属于同一房源/计划（跨房源 422）；同一 `(issue, target_type, target_id)` 唯一。
- **日志**：每次状态变更建议同时追加一条 log（可选，由前端决定是否填写内容）。

## 8. 主要异常

| 场景 | 响应 |
|---|---|
| 问题属他人 | 404 |
| 非法状态值 | 422 |
| 依据对象不存在/跨房源 | 404 / 422 |
| 重复关联 | 409 |
| 标题空或超长 | 422 |

## 9. 与其他模块协作

1. **M07 建问题**：调用 `IssueService.create(property_id, title, description, origin='claim', claim_id)`；本模块记录 `origin` 以便追溯。
2. **只读供 M10**：`IssueQuery.openByProperty(property_id)` 返回 `tracking` 的问题摘要（仅用于比较表"未处理问题"计数与展示，不参与打分）。
3. **绝不**调用 M04 修改信息项状态。

## 10. 验收标准

- 三态可流转；`closed_unresolved` 与 `resolved` 在 UI 可分列。
- 关闭问题后，关联信息项状态不变（跨模块断言）。
- 依据可关联五类对象；重复关联被拒。
- 越权 404。

## 11. 设计依据

阶段二 §4.1；阶段五 §3.9/§4.8；阶段四 §3.7；需求 §3.7/§4.7；总纲 D-41/D-49；契约 §2.8、§3.10。
