# 模块开发说明书：M07 extraction

> 上游依据：阶段二 §4.2、§7；阶段三 §5.2/§5.8、§6.2；阶段五 §3.7、§4.7；阶段四 §3.6.3；契约 §2.7、§3.9；总纲 D-100/D-101。

## 1. 定位与职责边界

- **负责**：`ExtractedClaim` 的持久化与去重对齐、五档处置（archive / create_issue / link_issue / keep / ignore）、`ClaimAligner` 三级裁决、**D-100 资格派生**、条目查询。
- **不负责**：条目的产生（M11 的 Agent 任务）；入档写路径（调用 M04 `ArchiveCommand`）；问题本体（调用 M09）。
- **不直接写** `information_items`／`source_assertions`／`issues`——一律经对方模块应用服务。

## 2. P0 功能与页面

| 功能 | 页面 |
|---|---|
| F-17 承诺审核（五档） | F23 |
| F-11 观察处置（三档，无 link_issue） | F21 |
| F-25 资格派生（供核对） | F25（数据侧） |
| F-05 的分诊侧落地 | F13（材料候选由 M04 承载，不在此模块） |

## 3. 数据对象与表

| 对象 | 表 | 要点 |
|---|---|---|
| ExtractedClaim | `extracted_claims` | `claim_type`(condition/commitment/open_question)、`disposition` 六值、`source_kind`、`resulting_item_id`/`resulting_issue_id`（可空，入档时同事务置位） |

## 4. 本模块负责的 API

| ID | 端点 | 要点 |
|---|---|---|
| COMM-05 | `GET /communications/{cid}/claims` | 按 `disposition` 过滤 |
| VIEW-07 | `GET /viewings/{vid}/claims` | 同上（路径属 M05，实现属本模块） |
| CLAIM-01 | `POST /claims/{clid}/dispose` | `{action, content?, value?, issue_id?}`；看房不提供 `link_issue` |

**对外服务（供 M08）**：`ClaimQuery.listAvailable(property_id)` 与资格派生函数 `derive_evidence_role(claim)`。

## 5. 依赖与被依赖

- **依赖**：M04（入档）、M05/M06（读来源版本/观察）、M09（建问题/关联问题）、M11（条目由任务写入）。
- **被依赖**：M08（资格装配）。

## 6. 代码结构与分层（A1：**复杂模块，保留 domain.py**）

```
modules/extraction/
  api.py        # 3 个路由（含两个挂在他人路径下）
  service.py    # 处置用例编排、跨模块调用、事务
  domain.py     # 五档状态机、ClaimAligner 三级裁决、D-100 资格派生
  repo.py       # extracted_claims
  schemas.py    # ClaimDTO
```

## 7. 关键流程与状态

**7.1 五档处置**

| action | 副作用 | 终态 |
|---|---|---|
| `archive` | 调 M04：创建或关联信息项＋断言（同事务，置 `resulting_item_id`/`resulting_assertion_id`） | `archived` |
| `create_issue` | 调 M09 建 Issue，置 `resulting_issue_id` | `issue_created` |
| `link_issue` | 调 M09 追加 link（**仅沟通条目**） | `issue_linked` |
| `keep` | 不改档案；保留原条目 | `kept` |
| `ignore` | 仅在处置列留痕 | `ignored` |

**7.2 D-100 资格派生（查表实现，不新增规则）**

| 条目状态 | 参与 | 展示身份 |
|---|---|---|
| `archived`（含修改后入档） | ✅ | 档案有效信息（并入①） |
| `kept` 且 `claim_type=commitment` | ✅ | **沟通记录中的单方陈述**（必须标注） |
| `kept` 且非 commitment | ❌ | — |
| `issue_created`／`issue_linked` | ❌ | — |
| `ignored` | ❌ | — |
| `pending` | ❌ | — |
| 曾入档但信息项 `excluded` | ❌ | 按"档案待确认，无法对照"展示 |

**7.3 对齐（ClaimAligner）**：可归一化值→程序比较优先；文本→采纳模型建议但不改基线；不确定→并列展示由用户裁决。

## 8. 主要异常

| 场景 | 响应 |
|---|---|
| 终态后再处置 | 409 `STATE_ILLEGAL` |
| 同 action 重复 | 200 幂等（返回当前条目） |
| 看房条目调 `link_issue` | 422（不允许） |
| `issue_id` 不存在或跨房源 | 404 / 422 |
| `archive` 时 item 已被排除 | 允许恢复后关联，或新建项（按 M04 规则，本模块不判断） |
| 条目属他人 | 404 |

## 9. 与其他模块协作

1. **写路径**：入档只经 `ArchiveCommand`，且**同事务**完成 item/assertion/回指三写。
2. **读**：来源版本走 `CommunicationQuery`，观察走 `ViewingQuery`，**禁止查表**。
3. **资格**：`derive_evidence_role` 只读本模块数据；M08 调用后自行装配展示。
4. **与 M11**：条目由 `extract_commitments`/`organize_observation` 写入；本模块不直接建 job。

## 10. 验收标准

- 五档处置副作用全部正确；终态不可改；同 action 幂等。
- 入档后 `resulting_item_id` 与断言可回溯。
- 资格派生对 7 种状态取值正确，`communication_claim` 必须带标注。
- 看房条目无 `link_issue` 选项。

## 11. 设计依据

阶段二 §4.2/§7；阶段三 §5.2/§5.8/§6.2；阶段五 §3.7；阶段四 §3.6.3；总纲 D-100/D-101；需求 §3.9/§4.9；契约 §2.7、§3.9。
