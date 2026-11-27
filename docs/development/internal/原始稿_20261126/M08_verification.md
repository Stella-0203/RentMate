# 模块开发说明书：M08 verification

> 上游依据：阶段五 §3.8、§4.9；阶段四 §3.8；契约 §2.9/§3.10；需求 §3.10/§4.10；总纲 D-76/N3/D-100。

## 1. 定位与职责边界

- **负责**：核对任务创建（同事务初始化 **10 行**）、合同材料关联、十项读取与展示数据装配、字面对照计算、逐项处置持久化、D-100 资格装配（调用 M07）。
- **不负责**：条款检索（M11 的 `extract_contract_items`，**本期可后置**）；档案值（M04）；条目资格规则本身（M07 提供）。
- **只对照固定十项**，不追加第 11 项，不输出法律结论。

## 2. P0 功能与页面

| 功能 | 页面 |
|---|---|
| F-18 合同十项核对 | F25 |
| F-19 未检索到条款 | F25（`display_hint`） |
| F-20 用户处置保存 | F25 逐项 |
| F-24 发起（并入 F25 顶部按钮） | F25 内 Dialog |

## 3. 数据对象与表

| 对象 | 表 | 要点 |
|---|---|---|
| VerificationTask | `verification_tasks` | `property_id` + 合同 `material_id`；`status`：`processing`/`completed` |
| VerificationItem | `verification_items` | `UNIQUE(task_id,item_code)`；`found`、`text_match` 三值、`disposition` 四值、`manual_excerpt`、`archive_item_id`、证据快照列 |

## 4. 本模块负责的 API

| ID | 端点 | 要点 |
|---|---|---|
| VER-01 | `GET /properties/{pid}/verifications` | 任务列表 |
| VER-02 | `POST /properties/{pid}/verifications` | 必带 `Idempotency-Key`；`{material_id}` 或上传；**同事务 10 行** |
| VER-03 | `GET /verifications/{vid}` | 十项＋资格条目＋`display_hint` |
| VER-04 | `GET /verification-items/{viid}` | 单项详情 |
| VER-05 | `POST /verification-items/{viid}/disposition` | accept/modify/ignore/manual |

## 5. 依赖与被依赖

- **依赖**：M03（归属）、M04（`ItemQuery.effectiveValues`）、M07（`ClaimQuery.listAvailable`＋`derive_evidence_role`）、M11（入队检索）。
- **被依赖**：无（终态展示模块）。

## 6. 代码结构与分层（A1：简单模块）

```
modules/verification/
  api.py        # 5 个路由
  service.py    # 任务创建与 10 行初始化、字面对照、处置持久化、资格装配
  repo.py       # verification_tasks / verification_items
  schemas.py    # VerificationTaskDTO / VerificationItemDTO
  constants.py  # 固定十项 item_code 与中文名
```

> 若后期规则变复杂（如引入多合同比对），可补 `domain.py`。

## 7. 关键流程与状态

**7.1 发起（两步式）**
① `POST /materials`（origin=contract）→ ② `POST /verifications {material_id}`（带幂等键）→ 同一事务插入 1 任务 + 10 行（`found=false`、`disposition=pending`）→ 校验 `count==10` → 入队 `extract_contract_items`（本期可关闭）→ 202。

**7.2 读取装配**
每项返回：合同摘录（可能为空）、`archive_value`（来自 M04）、`evidence[]`（来自 M07，含 `role`）、`text_match`、`display_hint`。
`display_hint` 规则：
- `found=false` → **"未检索到相关条款"**（仅描述合同侧）；
- 档案项 `pending`/`excluded` → **"档案信息待确认，无法对照"**（不得用"未检索到"）；
- 档案 `recheck` 或存在未决差异 → 注明该状态。

**7.3 字面对照**：规范化后字符串比较 → `match`/`mismatch`/`undetermined`；**不得**表述为事实一致、合同有效、无风险。

**7.4 处置**：逐项写 `disposition`；全部非 `pending` → 任务置 `completed`（写 `completed_at`）。处置**不改档案**。

## 8. 主要异常

| 场景 | 响应 |
|---|---|
| 材料不存在/跨计划 | 404/422 |
| 同材料已有未完成任务 | 409 `STATE_ILLEGAL` |
| 重复发起（同 Key） | 200/202 + `replayed=true` |
| 10 行初始化失败 | 500（事务回滚，不留半成品） |
| 非法 `item_code` | 422（仅固定十值） |
| 处置已终态项 | 409 或幂等 200（同 action） |

## 9. 与其他模块协作

1. **只读** M04 的有效值；**不回写**档案。
2. **资格**：必须调用 M07 的派生函数，不自建规则。
3. **合同材料**：通过 M04 的 link 关联到 `verification_task`。
4. **Agent 后置**：`extract_contract_items` 未接入时，10 行保持 `found=false`，由用户手填 `manual_excerpt`——**该降级不影响验收口径**（N3 允许）。

## 10. 验收标准

- 发起后恰 10 行；重复发起不产生第二份。
- `found=false` 显示"未检索到相关条款"；档案待确认显示"无法对照"。
- 逐项处置持久；全部处置后任务为 `completed`。
- 仅 `archived` 与 `kept+commitment` 进入证据；后者标"单方陈述"。
- 响应中不含任何法律结论字段。

## 11. 设计依据

阶段五 §3.8/§4.9；阶段四 §3.8；需求 §3.10/§4.10；总纲 D-76/N3/D-100；契约 §2.9、§3.10；阶段三 §5.4/§5.8。
