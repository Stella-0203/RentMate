# 模块开发说明书：M05 viewing

> 上游依据：阶段二 §4.1；阶段五 §3.5、§4.6；阶段四 §3.5；契约 §2.6/§3.9；需求 §3.6/§4.6。

## 1. 定位与职责边界

- **负责**：看房记录的创建与读取、**清单生成**（三来源合并）、清单编辑持久化、观察追加、触发观察整理（入队）、读取整理结果。
- **不负责**：条目的处置与入档（M07）；清单条目的来源数据本身（只读 M02/M04）。
- 清单一旦与记录绑定，**后续不按最新需求重算**（需求 §4.6）。

## 2. P0 功能与页面

| 功能 | 页面 |
|---|---|
| F-09 看房清单 | F21（创建后展示） |
| F-10 看房记录（多次、不覆盖） | F20 列表＋F21 详情 |
| F-11 的输入侧（观察） | F21 |

## 3. 数据对象与表

| 对象 | 表 | 要点 |
|---|---|---|
| ViewingRecord | `viewing_records` | `checklist` **JSONB**（`{id,text,source_type,source_ref,checked,note,order}`）；`checklist_generated_at` |
| ViewingObservation | `viewing_observations` | 只增不改 |
| ViewingChecklist | **合并进 `viewing_records.checklist`** | 不建独立表（阶段四 §2） |

## 4. 本模块负责的 API

| ID | 端点 | 要点 |
|---|---|---|
| VIEW-01 | `GET /properties/{pid}/viewings` | 列表（含时间与备注） |
| VIEW-02 | `POST /properties/{pid}/viewings` | 创建并**生成清单** |
| VIEW-03 | `GET /viewings/{vid}` | 含清单与观察 |
| VIEW-04 | `PATCH /viewings/{vid}` | 更新备注与**整份清单**（用户编辑结果） |
| VIEW-05 | `POST /viewings/{vid}/observations` | 追加文字观察（≤2000） |
| VIEW-06 | `POST /viewings/{vid}/organize` | 入队 `organize_observation`；需 `Idempotency-Key` |
| VIEW-07 | `GET /viewings/{vid}/claims` | 读 M07 的 `ExtractedClaim` |

## 5. 依赖与被依赖

- **依赖**：M03（归属）、M02（有效需求）、M04（待确认/差异项，用于清单）、M07（条目读取）。
- **被依赖**：M07（观察作为条目来源）、M10（不直接依赖，比较不读看房）。

## 6. 代码结构与分层（A1：简单模块）

```
modules/viewing/
  api.py        # 7 个路由
  service.py    # 创建、清单生成、清单回写、观察追加、入队
  repo.py       # viewing_records / viewing_observations
  schemas.py    # ViewingDTO / ChecklistItem
```

## 7. 关键流程与状态

**清单生成（需求 §4.6）**：三来源合并去重（按 `item_code` 或文本）——
1. **有效需求**（`status=active`，含偏好与硬性）；
2. **已确认档案信息**；
3. **待确认项与未决差异项**。
每条写入 `source_type`（`requirement`/`pending_item`/`difference_item`）与 `source_ref`；生成时记录 `checklist_generated_at`。

**编辑与重开**：VIEW-04 整份替换 `checklist`；之后 VIEW-03 只返回存储内容，**不重算**。

**多次记录**：每次 VIEW-02 新建一条记录；观察只挂当前记录；旧记录永不覆盖。

**整理**：VIEW-06 仅入队，不改变记录内容；`organize_observation` 由 M11 执行，产出条目由 M07 落库。

## 8. 主要异常

| 场景 | 响应 |
|---|---|
| 房源不属于当前用户 | 404 |
| 清单结构非法（缺 `id/text/order`） | 422 |
| 观察超长 | 422 |
| 重复触发整理（同 Idempotency-Key） | 200 + 既有 `job_id`（`replayed=true`） |
| 清单为空且无可用来源 | 允许生成空清单（不算错误），前端提示"暂无可生成条目" |

## 9. 与其他模块协作

1. **读**：`RequirementQuery.forChecklist`（M02）、`ItemQuery.listByProperty`（M04）——只读 DTO。
2. **写**：仅写自己的两张表；条目由 M07 写。
3. **入队**：调用 M11 的 `JobService.enqueue`，`enqueue_key=hash(task, viewings, id, updated_at)` 或用户提供的幂等键。

## 10. 验收标准

- 同房源两次看房，两条记录互不影响。
- 编辑清单后重新打开，内容与编辑一致（不被重算）。
- 清单能反映"有效需求／已确认／待确认／差异"四类来源。
- 观察追加后原观察不变；整理失败不影响记录。

## 11. 设计依据

阶段二 §4.1；阶段五 §3.5/§4.6；阶段四 §3.5；需求 §3.6/§4.6；总纲 D-05/D-34；契约 §2.6、§3.9。
