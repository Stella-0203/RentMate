# 阶段五定稿前定向自检报告

> **快照材料。** 本文记录 2026-11-22 定稿时的自检结论；其中"20 前台＋5 后台"口径已由《页面清单与页面关系分析》的 33 页（27＋6）取代，开发以页面清单为准。

**审查对象**：`RentMate 模块接口与数据交互设计说明_阶段五.md`（2026-11-22）。
**约束基线**：阶段一领域模型（INV-01～20、D-93～D-102）、阶段二架构（§6.5 任务、§7.4 五层、§8.5 双角色）、阶段三流程（S1–S9、DEC-1 方案 B、§5.8 资格表）、阶段四数据库（29 表、三键幂等、复合约束）。
**性质**：只读自检；不修改任何文档。

---

## 1. 总体结论

**通过，无必须修复项。** 4 项建议优化（均为文档措辞/补充，可在实现规范落实）；无新增项目组决策；B′/C6 维持待确认。阶段五可作为阶段六（技术实现与部署设计细化）与原型设计的输入。

---

## 2. 重点一：前端 API 与内部服务接口

**核查结果：职责划分合理，无重复/越界。**

- 前端 37 个端点全部映射到内部应用服务；无端点直接拼业务规则。逐类核对：
  - 认证/会话 5 个 → AuthService；资源路由均服务端归属校验（§4.1）。
  - 计划/需求 7 个 → Plan/RequirementService；无跨计划混用路径。
  - 房源/材料 9 个 → Property/MaterialService；`DELETE /materials/{mid}` 明确走墓碑＋清理任务（阶段四 §3.4.1）；`POST /materials/{mid}/extract` 强制 `Idempotency-Key`。
  - 档案 8 个 → ArchiveCommand 状态机（confirm/exclude/restore/resolveRecheck）＋DifferenceService.resolve；未提供直接 UPDATE 值的裸端点（正确——值变更必须经状态机）。
  - 看房/沟通/条目处置 8 个 → Viewing/Communication/ClaimService.dispose。
  - 核对 4 个 → VerificationService；十项处置走逐项端点。
  - 比较 7 个 → ComparisonService；`generate` 同步、`summarize` 异步。
  - 任务/后台 5 个 → JobService/Admin。
- **遗漏检查**：需求“暂搁”（shelve）在 §3.2 有接口，但 §4.3 API 表 `PATCH /requirements/{rid}` 未列 shelve 动作——建议在实现规范明确 `PATCH {status:'shelved'}`（建议优化 S1）。
- **潜在重叠检查**：`POST /items/{iid}/confirm` 与 `resolveRecheck` 分工清晰（首次确认 vs 待复核出口），无重复。
- **错误/事务/权限**：§4.1 错误码覆盖 401/403/404/409/413/415/422；事务边界在 §3 各接口 `tx` 列；资源级授权在 §2.1/§4.1 归属链。**明确**。

## 3. 重点二：dispose 统一接口

**核查结果：五档合法、影响对象明确、D-100 派生正确、无绕过路径。**

- 状态转换合法性（对照阶段三 §5.8/阶段一 INV-13）：

| action | claim 处置 | 副作用 | 合法前置 |
|---|---|---|---|
| archive | `pending`→`archived` | 调 ArchiveCommand 建/关联 item（已确认）＋断言（origin_claim）；同事务 | claim 属当前用户 property；pending |
| create_issue / link_issue | →`issue_created`/`issue_linked` | IssueService 创建/关联；`resulting_issue_id` 回写 | pending；link 时 issue 归属同 property |
| keep | →`kept` | 无 | pending |
| ignore | →`ignored` | 无 | pending |
| （已处置任意） | 拒绝 | STATE_ILLEGAL(409)；终态不可变 | — |

- **D-100 派生**：资格由 `disposition＋claim_type` 在应用层派生（库 §3.6.3 明确不建 `contract_eligible` 列）；前端无法通过任何 API 指定资格——**核对页读取时派生，无写入路径**。✓
- **重复提交**：`dispose` 幂等性未显式声明——同一 claim 二次 dispose 会命中 `disposition` 终态守卫返回 STATE_ILLEGAL；**建议**对“相同 action 重复提交”返回 200＋现状（幂等友好）（S2）。
- **历史保留**：条目处置留痕（disposed_by/at）＋入档链 `origin_claim_id`；`InformationHistory` 记录入档事件。✓
- **对象影响**：CommunicationRecord/版本不变；InformationItem 仅 archive 路径创建；Issue 仅 issue 路径创建——无混淆。

## 4. 重点三：AgentJob 与 L4/L5 分离

**核查结果：分离严格，无绕过路径。**

- Pipeline（§3.11）只产出候选并经所属模块回调持久化（待确认/待处置）；`archive` 状态机仅在 `confirm/modifyConfirm` 等**用户同步端点**被调用（§4.5）；`extract` 类端点返回 202 不触碰确认状态。
- 确认事务：锁 item（FOR UPDATE/version）→状态机→基线/History；幂等：重复 confirm 命中状态守卫 409；并发：version 乐观锁（阶段四 §7.3）。
- 失败恢复：job failed/needs_manual→手动录入路径（独立同步）；确认操作天然可重入（状态守卫）。
- 与阶段四一致：job 完成事务只写候选表＋job=succeeded；确认事务独立（阶段四 §7.2）。✓

## 5. 重点四：两项专项设计

### 5.1 比较摘要按需异步——通过，2 处补充

- 创建：`POST /results/{rid}/summarize`（Idempotency-Key）→ job；重复生成→新 ComparisonSummary 记录（追加不覆盖），前端取最新。✓ 快照不可变保持（`comparison_results` 列级权限只允许 stale 字段）。✓
- 失败重试：job 重试；`needs_manual` 时前端提示“摘要暂不可用”。✓
- **建议**：①明确“重新生成摘要”允许在同结果上多次触发（每次新 summary 记录），文档已隐含、建议显式一句（S3）；②`markStale` 时是否同时取消在跑的 summarize job——建议**不取消**（摘要无副作用，落库后自然过期）（S4，可接受）。

### 5.2 合同核对两步式——通过，1 处明确

- 两步含义：第一步上传合同材料（materials，parse 后可预览）；第二步 `POST /verifications {material_id}` 创建任务＋十行＋入队。✓ 无半完成正式结果：十行均为待处置，AgentJob 失败不产生正式记录。
- 用户确认边界：逐项 disposition 是唯一正式化动作。✓
- 重复/中断：任务创建建议带 Idempotency-Key（同合同重发起返回既有任务）（S5 建议）；中断后任务/十行持久，可继续处置。
- 依赖说明：合同材料 `origin='contract'` 经 material_links 关联 task（阶段四 §3.4.2 target_type 已含 `verification_task`）。✓

## 6. 原型衔接检查

- **覆盖**：20 前台页覆盖 S1–S9 全部场景；5 后台页覆盖 admin；四条交互链均为业务闭环（含处置与确认，非页面跳转）。
- **缺口（原型阶段可暂缓，非阻塞）**：
  - 信息历史页（#10）与来源追溯抽屉的交互细节未展开（API 已有）；
  - 任务中心（#20）的跨页提示方式未定义（轮询已定）；
  - 移动端比较/十项的卡片布局细节留 UI 阶段。
- **数据匹配**：各页 API 与数据需求逐条对照（§8.1 表），无缺 API。

## 7. 问题分级与清单

| 级别 | 编号 | 事项 | 处理 |
|---|---|---|---|
| 必须修复 | 无 | — | — |
| 建议优化 | S1 | §4.3 补 shelve 动作说明 | 实现规范 |
| 建议优化 | S2 | dispose 重复提交幂等语义（同 action 返回 200） | 实现规范 |
| 建议优化 | S3/S4 | 摘要重复生成/过期与在跑 job 的说明 | 文档一句 |
| 建议优化 | S5 | 核对任务创建补 Idempotency-Key | API 契约 |
| 实现阶段 | — | 历史页交互细节、任务中心提示、移动卡片布局 | UI 阶段 |

**无新增项目组决策**；B′/C6 维持既有状态。

---

## 8. 结论

阶段五设计通过定稿前自检：接口职责、dispose 语义、L4/L5 分离、两项专项设计与原型衔接均一致；4 项建议优化均可在实现规范中落实，不阻塞进入阶段六。
