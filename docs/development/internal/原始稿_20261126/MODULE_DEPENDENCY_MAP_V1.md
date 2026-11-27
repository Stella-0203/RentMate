# 模块依赖图 v1

> 依据：阶段二 §5.1（依赖规则）、§5.2（依赖图）、§4.2（边界要点）。**未改变任何依赖方向。**
> 箭头方向：`A --> B` 表示 **A 依赖 B**。

```mermaid
flowchart LR
  SH["shared<br/>错误/分页/时钟/ID/事务/StoragePort"]
  PT["ports<br/>LlmPort / StoragePort / AuthPort"]
  ID["M01 identity"]
  PL["M02 planning"]
  PR["M03 property"]
  AR["M04 archive"]
  VW["M05 viewing"]
  CM["M06 communication"]
  EX["M07 extraction"]
  VE["M08 verification"]
  IS["M09 issue"]
  CO["M10 comparison"]
  AG["M11 agent"]
  AD["M12 admin"]

  PL --> ID
  PR --> PL
  AR --> PR
  VW --> PR
  VW --> AR
  CM --> PR
  EX --> AR
  EX --> VW
  EX --> CM
  EX --> IS
  EX --> PT
  VE --> PR
  VE --> AR
  VE --> EX
  CO --> PR
  CO --> PL
  CO --> AR
  CO --> IS
  IS --> PR
  AD --> ID
  AD --> AG
  AD --> AR
  AD --> PL
  AD --> PR
  AG -. 实现 .-> PT
  SH -. 工具 .- ID
  SH -. 工具 .- AR
  SH -. 工具 .- EX
```

> 说明：`admin` 为聚合读取与演示重置，依赖面最广但只读（除 `audit_logs` 写入）。`agent` 不被任何业务模块依赖，而是通过 `LlmPort` 端口反向注入。

---

## 1. 拓扑层级（开发顺序）

| 层 | 模块 | 可开工前提 |
|---|---|---|
| **L0** | `shared`（错误/配置/日志/分页/ID/事务/StoragePort）、迁移框架 | 无 |
| **L1** | M01 identity | L0＋迁移 0001 |
| **L2** | M02 planning | M01 |
| **L3** | M03 property | M02 |
| **L4** | M06 communication、M09 issue | M03 |
| **L5** | M04 archive | M03＋StoragePort |
| **L6** | M05 viewing | M04（读有效值） |
| **L7** | M07 extraction | M04＋M05＋M06＋M09 |
| **L8** | M08 verification | M04＋M07 |
| **L9** | M10 comparison | M02＋M03＋M04＋M09 |
| **L10** | M11 agent | L0＋迁移（`agent_jobs`）；**不被依赖，可与 L4–L9 并行** |
| **L11** | M12 admin | M01＋M11（+ 各模块 `is_demo`） |

---

## 2. 可独立开发 / 有前置 / 需联调

| 类别 | 模块 | 说明 |
|---|---|---|
| **可独立开发**（仅依赖已稳定的上游接口） | M02、M03、M06、M09、M12 | 边界清楚、规则线性 |
| **有硬前置** | M04（需 StoragePort＋M03）、M05（需 M04 读接口）、M07（需 M04/M05/M06/M09）、M08（需 M04/M07）、M10（需 M02/M04/M09） | 必须等上游签名冻结 |
| **技术峰值、可并行** | M11 agent | 不被依赖，可与业务模块并行推进；但 `GET /jobs/{id}` 契约需尽早提供 |
| **聚合型** | M12 admin | 接口简单，但依赖全部表的 `is_demo` 标记 |

---

## 3. 必须优先提供的共享能力

| 能力 | 提供方 | 阻塞对象 | 建议时点 |
|---|---|---|---|
| 迁移 0001（核心 14 表） | S | M01–M03、M11 | 第 1–2 天 |
| `CurrentUser`／`Ownership` | M01 | 全部业务模块 | 第 2 天 |
| `constants/` 枚举 | S | 前端全部、M04/M08/M10 | 第 2 天 |
| `StoragePort` 实现 | S | M04 上传 | 第 3 天 |
| **`ArchiveCommand` 四个签名** | M04 | M07、M08（调用方） | **第 3 天必须冻结** |
| `ClaimAligner`／资格派生签名 | M07 | M08 | M07 开工当天 |
| `GET /jobs/{id}` 契约与状态枚举 | M11 | F10/F17/F21/F23/F25 五个前端页 | 第 2 天（契约已给） |

---

## 4. 关键路径与阻塞风险

```
迁移 0001 → identity → planning → property → archive(状态机) → extraction → verification
                                              ↘ comparison
```
- **最长链**：L0→L1→L2→L3→L5→L7→L8（7 段）。M04 状态机与 M07 处置是**唯一咽喉**，二者延期直接顺延 M08/M10。
- **M04 内部顺序**：材料（BE-4）→ 状态机（BE-5）→ 差异（BE-6）→ 待复核（BE-7）。**不可并行**，因共用同一状态机与 History 表。
- **M11 独立性强**，但若 `agent` 未就绪，M04 的"上传即提取"只能返回 `job=null`，前端需能降级展示（契约已允许）。

---

## 5. 需前后端联调的接口（按模块）

| 模块 | 联调重点 |
|---|---|
| M01 | Cookie 会话建立、CSRF 双提交、401 跳转、422 注册重复 |
| M02/M03 | 列表分页、四态更新、计划切换 |
| M04 | multipart 上传、原文下载、墓碑删除后 `404`、`impact` 预览 |
| M05 | 清单结构（JSONB）渲染与回写 |
| M06 | 版本列表、附件展示 |
| M07 | 五档处置的副作用是否立即反映到 F12 |
| M08 | 十项固定渲染、`display_hint` 文案、逐项处置持久化 |
| M10 | 矩阵渲染、`stale` 徽标、维度排序回写 |
| M11 | 轮询退避、终态停止、`failed/needs_manual` 的降级 UI |
| M12 | 聚合计数、重置后演示数据恢复 |

---

## 6. 禁止事项（来自阶段二 §5.1）

1. 跨模块 import 对方 `infra`／ORM；跨模块直接写对方表；路由里拼 SQL。
2. `agent` 被业务模块直接依赖（应经 `LlmPort`）。
3. `domain` 层 import `pydantic_ai` 或具体适配器。
4. 为方便分工而反向依赖（如让 M04 依赖 M07）。
