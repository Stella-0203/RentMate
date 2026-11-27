# 模块开发说明书：M04 archive

> 上游依据：阶段二 §4.2、§6.2；阶段三 §5.8；阶段五 §3.4、§4.4–§4.5；阶段四 §3.4、§5；契约 §2.4–§2.5、§3.5–§3.8、§4.3–§4.7；需求 §4.4–§4.5。
> **本模块是唯一允许写 `information_items` 的模块。** 也是全项目最大模块（承载 BE-4/5/6/7 四个工作包）。

## 1. 定位与职责边界

- **负责**：材料上传与存储编排、材料引用（多态）、删除影响预览、墓碑删除与清理入队；信息项状态机（I1–I8）、确认/排除/恢复、基线、历史；来源断言；差异开合与四出口；待复核四出口（D-104）；档案分区查询与来源追溯。
- **不负责**：抽取（M07/M11）；看房与沟通记录本身（M05/M06）；问题（M09）；比较（M10）。
- **不负责**：`AgentContext` 组装与 LLM 调用（M11）。

## 2. P0 功能与页面

| 功能 | 页面 |
|---|---|
| F-04 材料保存 | F17、F18 |
| F-06 用户确认 | F13（内联于 F12）、F16 |
| F-07 来源差异 | F14（Drawer） |
| F-08 材料删除 | F19（Dialog） |
| F-22 来源追溯 | F15（三段抽屉） |
| F-23 来源修改复核 | F12 待复核区（D-104） |
| F-24 来源失效披露 | F12/F25/F10 徽标 |
| F-26 多条件信息 | F12（兄弟项并列） |

## 3. 数据对象与表

| 对象 | 表 | 要点 |
|---|---|---|
| Material / MaterialLink | `materials`、`material_links` | 材料属**计划**；`storage_key` 唯一；`target_type` 6 值 |
| InformationItem | `information_items` | 四态＋`group_id`/`condition_label`；基线三列；`version` 乐观锁 |
| SourceAssertion | `source_assertions` | 三可空载体 FK；`source_status`；`dedupe_key` 部分唯一 |
| InformationHistory | `information_history` | 仅 INSERT；12 类 `event_type` |
| DifferenceRecord(+assertions) | `difference_records`、`difference_record_assertions` | `UNIQUE(item_id) WHERE status='open'` |

## 4. 本模块负责的 API

| 组 | 端点 |
|---|---|
| 材料 | MAT-01 列表、MAT-02 上传、MAT-03 详情、MAT-04 原文、MAT-05 impact、MAT-06 删除、MAT-07 重新提取、MAT-08 claims、MAT-09 link、MAT-10 unlink |
| 信息项 | ITEM-01 分区、ITEM-02 手动录入、ITEM-03 详情、ITEM-04 confirm、ITEM-05 exclude、ITEM-06 restore、ITEM-07 recheck、ITEM-08 history、ITEM-09 differences |
| 差异 | DIFF-01 resolve |

**对外服务（供其他模块）**：`ItemQuery.effectiveValues`、`ItemQuery.listByProperty`、`ArchiveCommand.confirm/modifyConfirm/exclude/restore/resolveRecheck/resolveDifference`、`ArchiveCommand.markAssertionsDeleted(material_id)`、`MaterialService.*`。

## 5. 依赖与被依赖

- **依赖**：M03（归属）、`StoragePort`、M01（用户）、M11（入队提取/清理）。
- **被依赖**：M05（读有效值生成清单）、M07（入档写路径）、M08（读有效值＋写 `archive_item_id`）、M10（读有效值）、M12（重置）。

## 6. 代码结构与分层（A1：**复杂模块，保留 domain.py**）

```
modules/archive/
  api_material.py    # 材料 10 个路由（与 items 拆文件，避免共同编辑区）
  api_items.py       # 信息项 9 + 差异 1 个路由
  service.py         # 用例编排、事务边界、跨模块调用
  domain.py          # 状态机 I1–I8、不变量、基线规则、差异裁决、资格派生
  repo.py            # 7 张表的仓储（按模块内聚）
  schemas.py         # MaterialDTO / ItemDTO / DifferenceDTO / HistoryDTO
```

## 7. 关键流程与状态

**7.1 材料上传**
`POST /properties/{pid}/materials` → 校验类型/大小/magic bytes → 写盘（`StoragePort`）→ `INSERT materials`（`plan_id` 取房源所属计划）→ 可解析文本材料入队 `extract_material` → 同事务提交 → 202。

**7.2 材料删除（B1 全保留）**
同一事务内：置 `deleted_at`/`content_deleted_at` → **先固化 `storage_key` 入队 `cleanup_material_file`** → 清空 `content_text/parsed_text/storage_key` → `material_links` 置 `unlinked_at` → 断言置 `source_status='deleted'` 且 `excerpt=NULL` → 提交。物理删除由 Worker 执行。

**7.3 信息项状态机（I1–I8）**
`pending → confirmed`（写基线＋History）；`confirmed → excluded`（差异休眠）；`excluded → confirmed/pending`（恢复，有基线回 confirmed）；`confirmed → recheck`（来源实质修改）；`recheck → confirmed`（keep/adopt/split）；`recheck → recheck`（uncertain＋开差异）；`pending` 可被排除。**禁止在 API 层直接改状态字段。**

**7.4 冲突（S4-A/S4-B）**
新来源与已确认值不一致 → 保留原基线、新断言独立保存、`difference_records` 置 open（已存在 open 则**并入**，不重复建）→ 用户四出口裁决 → 按结论更新基线/兄弟项/差异状态。

**7.5 待复核（D-104）**
触发：来源实质修改（断言值/条件变化或断言消失）。`POST /items/{iid}/recheck` 四出口：keep（回 confirmed、基线不变）、adopt（更新基线、旧断言 superseded）、split（建兄弟项）、uncertain（**保持 recheck** 并开差异）。**处置前不得自动解除。**

## 8. 主要异常

| 场景 | 响应 |
|---|---|
| 超限/格式不支持 | 413 / 415 |
| 原文已墓碑 | 404（`impact` 仍可查） |
| 重复删除 | 204（幂等） |
| 重复确认/非 pending 确认 | 409 `STATE_ILLEGAL` |
| 乐观锁不匹配 | 409 `VERSION_CONFLICT` |
| 非 recheck 状态调 recheck | 409 `STATE_ILLEGAL` |
| split 缺 `condition_label`/`conditions` | 422 |
| 已 resolved 的差异再 resolve | 409 |
| 并发建差异撞唯一索引 | 捕获后重查并入（S4-A） |

## 9. 与其他模块协作

1. **写路径唯一**：M07 处置入档必须调用 `ArchiveCommand`，不得自行 `INSERT information_items`。
2. **读路径**：M05/M08/M10 通过 `ItemQuery` 读，不查表。
3. **签名冻结**：`ArchiveCommand` 四个方法＋`markAssertionsDeleted` 必须在开发第 3 天冻结，供 M07/M08 对接。
4. **与 M11**：入队只提供 `enqueue(task_type, target, payload, key)`，不直接操作 `agent_jobs` 之外的任务语义。

## 10. 验收标准

- I1–I8 八条迁移单测全绿。
- 确认后存在基线与 `confirmed` 历史；修改后确认保留原始摘录。
- 冲突不覆盖原值；差异 open 唯一；四出口副作用正确。
- recheck 四出口正确；uncertain 后仍 recheck；处置前刷新不变。
- 删除后：原文 404、已确认值保留并标"来源不可查证"、文件被 Worker 清理。
- 兄弟项按条件并列、不折叠。

## 11. 设计依据

阶段二 §4.2/§6.2；阶段三 §5.8；阶段五 §3.4/§4.4/§4.5；阶段四 §3.4/§5；需求 §3.4/§3.5/§4.4/§4.5.3/§4.5.4；总纲 D-25/D-26/D-93～D-102；契约 §2.4/§2.5、§3.5–§3.8、§4.3–§4.7；B1；D-104。
