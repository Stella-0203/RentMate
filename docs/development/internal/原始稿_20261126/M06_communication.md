# 模块开发说明书：M06 communication

> 上游依据：阶段二 §4.1；阶段五 §3.6、§4.7；阶段四 §3.6；契约 §2.7/§3.9；需求 §3.9/§4.9。

## 1. 定位与职责边界

- **负责**：沟通记录与**不可变版本**、新建即入队提取、修改生成新版本、附件以材料引用关联。
- **不负责**：承诺条目的提取与处置（M07）；附件文件本体（M04）。
- 版本只追加不修改；`current_version` 指向最新版本。

## 2. P0 功能与页面

| 功能 | 页面 |
|---|---|
| F-16 沟通记录（含版本与附件） | F22 列表、F23 详情 |

## 3. 数据对象与表

| 对象 | 表 | 要点 |
|---|---|---|
| CommunicationRecord | `communication_records` | 原文直存于版本；附件经 `material_links` 关联 |
| CommunicationVersion | `communication_versions` | `UNIQUE(record_id, version_no)`；**不可 UPDATE** |

## 4. 本模块负责的 API

| ID | 端点 | 要点 |
|---|---|---|
| COMM-01 | `GET /properties/{pid}/communications` | 列表（含当前版本摘要） |
| COMM-02 | `POST /properties/{pid}/communications` | 建记录＋v1＋入队 `extract_commitments`；可选 `attachment_material_ids` |
| COMM-03 | `GET /communications/{cid}` | 当前版本＋历史版本＋附件 |
| COMM-04 | `POST /communications/{cid}/versions` | 生成新版本（`version_no+1`）＋入队提取 |

> `GET /communications/{cid}/claims`（COMM-05）由 M07 实现，路由挂在本模块路径下，前端不感知归属。

## 5. 依赖与被依赖

- **依赖**：M03（归属）、M04（附件引用：`MaterialLinkService.link`）、M11（入队）。
- **被依赖**：M07（读版本作为条目来源）、M08（经 M07 的资格派生间接使用）。

## 6. 代码结构与分层（A1：简单模块）

```
modules/communication/
  api.py        # 4 个路由
  service.py    # 建记录/新版本、版本号生成、附件 link、入队
  repo.py       # communication_records / communication_versions
  schemas.py    # CommunicationDTO / VersionDTO
```

## 7. 关键流程与状态

- **新建**：`occurred_at` + `content` 必填 → 建记录 → 建 v1（`version_no=1`）→ 附件逐个 `link` → 入队 `extract_commitments`（`enqueue_key` 含 version id）→ 201。
- **修改/追加**：插入新版本（不 UPDATE 旧行）→ 入队新提取 → **旧任务不回收**（其候选指向旧版本，符合 INV-06）。
- **状态**：记录本身无状态机；版本无状态；条目状态在 M07。

## 8. 主要异常

| 场景 | 响应 |
|---|---|
| 记录不属于当前用户 | 404 |
| `content` 为空/超长 | 422 |
| 附件材料跨计划 | M06 端点 422；M04 API 按 API-MAT-09 返回 404 OVERREACH |
| 重复提交同一次修改 | 允许（产生新版本）；前端应防重复点击 |
| 记录不存在 | 404 |

## 9. 与其他模块协作

1. **附件**：只调用 `MaterialLinkService.link(material_id, 'communication', cid)`，不直接写 `material_links`。
2. **入队**：`JobService.enqueue('extract_commitments', 'communication_version', version_id, key, payload)`。
3. **M07 读版本**：通过 `CommunicationQuery.getVersion(id)` 提供只读 DTO；**禁止** M07 直接查 `communication_versions`。
4. **待复核联动（D-104）**：新版本导致断言变化时，由 M04 在写断言时触发待复核，本模块不感知。

## 10. 验收标准

- 追加版本后，旧版本内容与 `version_no` 不变。
- 每次新版本都产生一次提取任务；旧任务的候选仍指向旧版本。
- 附件在详情中可见，且可通过 `GET /materials/{id}/content` 下载。
- 越权 404。

## 11. 设计依据

阶段二 §4.1；阶段五 §3.6/§4.7；阶段四 §3.6；需求 §3.9/§4.9；总纲 G2/D-71；契约 §2.7、§3.9。
