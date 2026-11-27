# 数据库设计五项必须修复问题——跨阶段依据与影响分析报告

**日期**：2026-11-21
**审查对象**：阶段一《领域模型设计说明（收敛稿）》、阶段二《系统总体架构设计方案》、阶段三《核心业务流程与 Agent 设计方案》、阶段四《数据库设计方案》、上一轮《数据库设计定向技术自检报告》。
**性质**：只读分析；不修改任何正式文档；推荐方案不等于项目组已确认决定。
**引用约定**：`文件 §章节 L行号`；阶段一简称“领”，阶段二“架”，阶段三“流”，阶段四“库”。

---

## A. 总览

| # | 问题 | 正式文档依据 | 是否真实缺陷 | 需改 DB 结构 | 需同步阶段二/三 |
|---|---|---|---|---|---|
| 1 | AgentJob 最大执行次数与退避不一致 | 架 §6.5.5 L347；流 §5.0 L266；库 §3.10.1 L722、§7.1 L907 | **是**（语义/文档矛盾） | 否 | **是（架/流）** |
| 2 | 材料删除混淆 DB 事务与物理文件删除 | 领 §7 L166、§4.1 L96、§6 L146；流 S2 L82–91、§6.3 L433；库 §3.4.1 L264 | **是**（确定缺陷） | **是**（`materials` 唯一 `storage_key`；`agent_jobs` 任务类型） | **是（架/流）** |
| 3 | 基线断言、差异关联缺复合约束 | 领 INV-19 L194、INV-05 L180、INV-13 L188；库 §3.4.3/§3.4.4/§3.4.6/§3.4.7/§3.6.3 | **是**（追溯链缺 DB 归属约束） | **是**（复合唯一/外键、join 表 `item_id`） | 否 |
| 4 | AgentJob 幂等键未区分请求重试与主动重提 | 架 §6.5.6 L355–356；流 §5.0 L261、§6.3 L432、§10.2 L536；库 §3.10.1 L710、§3.4.4 L355、§3.6.3 L517 | **是**（且存在跨阶段命名冲突） | **字段重命名/语义重定义**（不加列） | **是（架/流）** |
| 5 | 核心不可变对象仅文字声明 | 领 L31/33/40、INV-16 L191；流 §6.4 L435–446；库 §7.4 L935–939、§3.9.4、§3.8.2 | **是**（无 DB 保护） | 否（权限/触发器） | 否 |

**结论**：五项均有正式依据，均为真实缺陷/缺口。**第 2、3 项必须改表结构**；第 4 项需字段重命名与语义重定义；第 1、5 项为文档/权限层修正。阶段二、三需同步第 1、2、4 项（尤其第 4 项存在命名冲突）。B′、C6 不受直接影响，保持原状态。

---

## B. 五项问题详细核查

### B1 AgentJob 重试次数与退避策略

**涉及文档**
- 架 §6.5.5 L347：“最大 3 次（含首次）；`next_attempt_at` 指数退避 30s、60s、120s（上限 5 分钟）。”
- 流 §5.0 L266：“失败路径：retry ≤3（30/60/120s）→ failed / needs_manual。”
- 库 §3.10.1 L710/L722：`max_attempts` 默认 3；`CHECK attempt >= 0 AND max_attempts >= 1 AND attempt <= max_attempts`；§7.1 L907：“可重试错误置回 `queued`＋`next_attempt_at`（30/60/120s）。”

**当前设计准确描述**
- `attempt` 初始 0；每次领取 +1；`max_attempts=3`；领取条件含 `attempt < max_attempts`；回收时 `attempt >= max_attempts` 置 failed。
- 实际执行：attempt=1（首次）、2（第 1 次重试）、3（第 2 次重试）；第 3 次失败即终止。**退避仅 30s、60s 被使用；120s 永不使用。**

**已确认约束**
- 架 §6.5.1 L288：“failed＝达最大尝试次数或不可重试错误”；§6.5.4 L340：“回收前若 attempt >= max_attempts，置 failed”；§6.5.8 L370：终态集合。语义指向“总执行次数含首次”。

**真实缺口**
- `max_attempts` 语义未写明“总次数 vs 重试次数”；30/60/120 列表与“含首次”不匹配；流 §5.0 的 `retry ≤3` 可被读为“3 次重试”（总 4 次）。实现者可能把 `max_attempts` 设为 4 或期望 120s，导致行为不一致。

**影响场景**
- 网络抖动/429 连续失败时，实际只重试 2 次而非文档暗示的 3 次；或实现者设 `max_attempts=4`，总执行 4 次，与 CHECK/回收语义不一致；`needs_manual` 触发时点不确定。

**推荐方案（总次数语义，P0）**
- `max_attempts`＝**最大总执行次数（含首次）**，默认 3；`attempt`＝已开始的执行次数（1..3）。
- 仅 `attempt < max_attempts` 可重试；退避：第 1 次失败后 30s、第 2 次失败后 60s；第 3 次失败→`failed`/`needs_manual`。120s 仅在 `max_attempts >= 4` 时使用（或删除该值）。
- 领取 SQL 已含 `attempt < max_attempts`；回收先 `reap_expired()` 将 `attempt>=max` 置 failed；置回 queued 清空租约；终态写 `finished_at`。生命周期闭合。
- 若产品坚持“3 次重试”，则统一改为 `max_attempts=4`、退避 30/60/120；二者只能选一，不能混用。

**修改范围**
- 架 §6.5.5 L347；流 §5.0 L266、§8.1 L470；库 §3.10.1 L710/L722、§7.1 L907。无表结构变更。

---

### B2 材料删除与物理文件清理

**涉及文档**
- 领 §7 L166：“用户删除：文件/缓存/摘录删，候选记录与元数据留，未确认值按来源清除。”
- 领 §4.1 L96：材料删除→来源断言置“已删除”、摘录按 D5 清除；§6 L146：“删材料解除全部当前 link、留历史元数据”；INV-04 L179。
- 流 S2 L82–91：仅“上传→保存原件→解析→自动建任务”；**未列材料删除步骤**；§6.3 L433：“材料删除→任务 `cancelled`（写入前检查目标存在性）”。
- 库 §3.4.1 L264：“**同一事务内**：将 `material_links`…置 `unlinked_at`；将 `source_assertions`…；候选记录/元数据保留”；同段写“清除 `content_text/parsed_text/storage_key`，物理文件删除”。§5 L816–817 同义。

**当前设计准确描述**
- DB 事务：墓碑、清空内容字段、解除 link、更新断言、**删除物理文件**；全部视为一个事务。
- 物理文件通过 `storage_key` 指向本地卷/对象存储；删除操作不在 DB 事务内可回滚。

**已确认约束**
- 材料删除必须保留候选记录/来源元数据/历史；已确认信息不受影响；来源断言置 deleted、摘录清空（领 §7 L166、§4.1 L96；D5/D-97）。
- MaterialLink 解除≠删除材料；删材料解除全部当前 link（领 §6 L146、INV-04 L179）。

**真实缺口**
- **确定缺陷**：DB 事务无法原子回滚文件系统/对象存储；“同一事务内删除文件”不成立。
- 失败后果：
  - DB 提交成功、文件删除失败→材料已墓碑、路径已清空，文件残留（隐私/存储泄漏），无法从 DB 再定位清理。
  - 文件已删除、DB 回滚→材料仍活跃、路径指向已删文件，预览/提取失败。
  - `storage_key` 无唯一约束；若未来按 checksum 共享物理文件，删除会误删共享文件。

**推荐方案（复用现有任务表）**
1. **DB 事务只做**：墓碑、清空 `content_text/parsed_text/storage_key`、解除全部活跃 link、断言置 deleted/摘录清空、**插入清理任务**（`agent_jobs`，`task_type='cleanup_material_file'`，`target_type='material'`，`target_id=material_id`，`payload={storage_key}`，`enqueue_key=hash('cleanup_material_file',material_id,deleted_at)`）；提交。
2. **Worker 提交后**领取清理任务，删除物理文件；文件不存在视为成功（幂等）；失败按 B1 重试；最终 `needs_manual`＋告警。
3. DB 失败→清理任务未入队→文件保留、数据一致；文件失败→DB 已墓碑、任务重试，不阻塞用户。
4. `materials` 增加 `UNIQUE(storage_key) WHERE storage_key IS NOT NULL`；P0 **不做物理文件去重**（即使 checksum 相同也各存一份），避免误删共享文件。若未来去重，需独立文件对象/引用计数表（P1）。
5. `agent_jobs.task_type` CHECK 增加 `cleanup_material_file`；`target_type` 已含 `material`；Worker 增加分支；无需新表。若团队坚持 Agent 任务与维护任务分离，可新增 `maintenance_jobs`（不推荐，重复租约/重试逻辑）。

**跨阶段影响**
- 阶段二 §6.5 需说明 `agent_jobs` 可承载维护任务（或新增维护任务表）；阶段三 S2 需补“材料删除→清理任务→Worker 删文件”的步骤（当前 S2 无删除流程）；阶段四 §3.4.1/§5/§7 改事务边界。
- 阶段一无需改；删除规则仍是 D5/D-97。

**修改范围**
- 库 §3.4.1 L264、§5 L816–817、§7.1/§7.2、§3.10.1 L689–727；架 §6.5.1/§6.5.4；流 S2 L82–91。表结构：`materials` 唯一索引、`agent_jobs` CHECK 值。

---

### B3 跨表追溯关系与一致性约束

**涉及文档**
- 领 §3.3 L66–86（入档双向引用）；INV-19 L194（三引用同生同缺）；INV-05 L180（断言只属一个信息项）；INV-13 L188。
- 领 §4.2 L108–110（来源删除/历史保留）；§6 L146/§5 L120（MaterialLink/入档产物）。
- 库 §3.4.3 L303（`baseline_assertion_id` FK DEFERRABLE）；§3.4.4 L327–345（`item_id`、`origin_claim_id`、`dedupe_key`）；§3.4.6 L385（`item_id`）；§3.4.7 L408–409；§3.6.3 L499–501；§3.8.2 L593/598；§3.9.2 L634–635。

**当前 FK/UNIQUE 保证什么**

| # | 关系 | 当前约束 | 保证 | 不能保证 |
|---|---|---|---|---|
| 1 | `information_items.baseline_assertion_id → source_assertions.id` | 普通 FK（DEFERRABLE） | 断言存在 | 断言属于同一 `item_id` |
| 2 | `extracted_claims.resulting_item_id/resulting_assertion_id` | 两个普通 FK；`source_assertions.origin_claim_id` 唯一 | 记录存在；一条目一条断言 | 断言属于该 item；item 属于该 property；`origin_claim_id=claim.id` |
| 3 | `difference_record_assertions(difference_id, assertion_id)` | 两个普通 FK；`UNIQUE(difference_id,assertion_id)` | 差异/断言存在；不重复 | 断言与差异属于同一 `item_id` |
| 4 | `verification_items.archive_item_id → information_items.id` | 普通 FK SET NULL | 档案项存在 | 档案项与任务同 `property_id` |
| 5 | `comparison_plan_properties(comparison_plan_id, property_id)` | 复合 PK；两 FK | 关联存在；不重复 | 房源与比较方案同 `plan_id` |
| 6 | `material_links` / `issue_links` | 多态 target；无目标 FK | 记录存在 | 目标存在、同计划、未删除 |

**真实缺口**
- 普通 FK 只保证“记录存在”，不保证“业务归属正确”；可能出现 A 信息项的断言挂到 B 的基线、差异记录关联另一信息项的断言、核对项引用其他房源档案、比较方案混入其他计划房源。
- 入档链（INV-19）要求 `assertion.item = claim.resulting_item`、`assertion.origin_claim = claim`、`item.property = claim.property`；DB 仅保证存在，应用层需同事务校验。

**推荐方案（按关系选择）**

| # | 推荐方式 | 具体 |
|---|---|---|
| 1 | **DB 复合唯一＋复合 FK（必须）** | `source_assertions` 增加 `UNIQUE(id,item_id)`；`information_items` 增加 `FOREIGN KEY (baseline_assertion_id,id) REFERENCES source_assertions(id,item_id) DEFERRABLE INITIALLY DEFERRED` |
| 2 | **应用事务校验（必须）** | 入档事务校验 `assertion.item_id=claim.resulting_item_id`、`assertion.origin_claim_id=claim.id`、`item.property_id=claim.property_id`；不满足回滚。`UNIQUE(origin_claim_id)` 保留；可选复合 FK（循环复杂，P0 不做） |
| 3 | **DB 复合唯一＋复合 FK（必须）** | `difference_records` 增加 `UNIQUE(id,item_id)`；`difference_record_assertions` 增加 `item_id uuid NOT NULL`，复合 FK `(difference_id,item_id)→difference_records(id,item_id)`、`(assertion_id,item_id)→source_assertions(id,item_id)`；保留 `UNIQUE(difference_id,assertion_id)` |
| 4 | **应用事务校验＋巡检（建议）** | 校验 `archive_item.property_id=task.property_id`；若愿加成本，`verification_items` 加 `property_id`＋复合 FK；P0 先应用＋巡检 |
| 5 | **应用事务校验＋巡检（建议）** | 校验每个 `property.plan_id=comparison_plan.plan_id`；可选 `plan_id` 列＋复合 FK；P0 先应用＋巡检 |
| 6 | **统一服务＋巡检（可接受）** | `MaterialLinkService`/`IssueLinkService` 校验目标存在、同计划；目标删除时解链；定期孤儿巡检；不拆多表 |

**巡检**
- baseline/差异/入档/核对/比较/多态 link 的归属不一致查询；详见 §C 表。
- 复合 FK 落地后，基线/差异巡检应为 0；入档/核对/比较/多态仍需巡检。

**跨阶段影响**：阶段一规则不变；阶段二/三不变；仅库结构＋应用事务＋巡检。

---

### B4 AgentJob 幂等键与主动重新提取（含跨阶段命名冲突）

**涉及文档**
- 架 §6.5.6 L355：“任务重试幂等：`job_id` 为幂等键；…同一 job 的候选写入使用 `job_dedupe_key = hash(job_id + target_item_code + normalized_content + locator)`，重跑 `get_or_create`。”
- 架 §6.5.6 L356：“跨任务去重：用户重新提取是新 job，使用 `content_key = hash(property_id + target_item_code + normalized_content + locator)` 与已有候选/条目对齐。”
- 流 §5.0 L261：“创建 AgentJob（task_type, payload, `job_dedupe_key`）”；§6.3 L432：“重新提取：新 job＋新候选；`content_key` 对齐已有条目”；§10.2 L536：DEC-1 自动/手动规则。
- 库 §3.10.1 L710：“`job_dedupe_key`…唯一，防重复建任务”；§3.4.4 L355：`UNIQUE(dedupe_key)`、`UNIQUE(origin_claim_id)`；§3.6.3 L517–518：按版本/观察的部分唯一＋`UNIQUE(dedupe_key)`。

**发现的真实冲突（比上一轮更具体）**
- 阶段二 `job_dedupe_key`＝`hash(job_id + …)`，是**同一 job 内候选写入幂等键**，必须在 job_id 已存在后计算。
- 阶段三 §5.0 却在**创建 AgentJob 时**传入 `job_dedupe_key`；此时 job_id 尚未生成（或刚生成），与阶段二公式冲突。
- 阶段四 `agent_jobs.job_dedupe_key` 是**建任务去重键**（唯一、防重复建任务），与阶段二的“候选写入键”同名但语义相反；若照阶段二公式，每个 job 值都不同，永远无法防重复建任务。
- 结论：**同名不同义 + 创建时无法计算**，是跨阶段真实冲突，不只是“未定义”。

**场景 A（请求重复提交）**：网络超时/重复点击/客户端重试，应返回同一 job，不重复建任务。
**场景 B（用户主动重新提取）**：应创建新 job，允许新一轮；已有候选/条目/历史保留，不重复写入。

**推荐键语义（最小改动）**

| 键 | 位置 | 作用 | 生成/生命周期 |
|---|---|---|---|
| `enqueue_key`（重命名现 `agent_jobs.job_dedupe_key`） | `agent_jobs` | **建任务幂等**；唯一 | 自动触发：`hash(task_type,target_type,target_id,target_version)`（材料 `updated_at`/checksum；沟通 `version_no`；观察/核对/比较用创建时间或结果 id）。手动触发：客户端 `Idempotency-Key`（同一动作重试复用；新点击新 key；未带时服务端生成 UUID＋UI 防抖）。新版本/新动作→新 key。 |
| `write_key`（阶段二 `job_dedupe_key` 的语义） | `source_assertions`/`extracted_claims` | **同一 job 重试写入幂等** | `hash(job_id,target_item_code,normalized_content,locator)`；可用 `UNIQUE(agent_job_id,dedupe_key) WHERE agent_job_id IS NOT NULL` 实现，不新增列 |
| `content_key`/`dedupe_key`（阶段二 `content_key` 的语义） | `source_assertions`/`extracted_claims` | **跨任务业务去重/对齐** | `hash(property_id,item_code,source_type,carrier_ref,normalized_content,locator)`；不含 job_id；唯一/索引；新来源/新版本→新键 |
| `content_hash` | `extracted_claims` | 同源内容二次防线 | 按 `communication_version_id`/`viewing_observation_id` 部分唯一；不承担任务幂等 |

**场景闭合**
- A：同一 `enqueue_key` 命中唯一→返回已有 job；不重复建任务。
- B：新 `enqueue_key`→新 job；`content_key` 命中→复用已有断言/条目，不重复写；job 可 succeeded 且新增 0 条，UI 提示“无新信息”。
- 自动/手动：DEC-1 自动（材料/沟通新版本）用版本键；手动（观察/核对/摘要）用 Idempotency-Key；与阶段三不冲突。
- 任务级幂等与业务去重边界：`enqueue_key` 管“是否新建 job”；`write_key` 管“同一 job 重试是否重复写”；`content_key` 管“跨 job 是否重复建项/断言”。

**修改范围**
- 架 §6.5.6 L355–356：重命名/定义三键；流 §5.0 L261、§6.3 L432；库 §3.10.1 L710（`enqueue_key`）、§3.4.4 L355（`dedupe_key` 语义＋`UNIQUE(agent_job_id,dedupe_key)`）、§3.6.3 L517–518、§7.1 L910。字段重命名（`job_dedupe_key`→`enqueue_key`）＋语义重定义，无新增列。

---

### B5 核心不可变对象的保护机制

**涉及文档**
- 领 L31 ViewingObservation“不可变”；L33 CommunicationVersion“不可变”；L40 ComparisonResult“不可变快照”；L26 History“追加”；L37 IssueLog“追加”；L35 VerificationItem“处置态”；INV-16 L191；§7 L164–174。
- 流 §6.4 L435–446：比较结果快照不可变、摘要独立、逐项处置终态。
- 库 §7.4 L935–939：仅列 `information_history`/`issue_logs`/`communication_versions`/`comparison_results`/`audit_logs` 的权限/触发器方向；**未覆盖** `verification_items` 证据快照、`viewing_observations`、`comparison_summaries`；且为文字，无 DDL/权限落地。

**对象级保护策略表**

| 对象 | 业务理由 | 必须不可变字段 | 允许更新字段 | 当前保护 | 推荐 |
|---|---|---|---|---|---|
| ComparisonResult | 一次比较的可复核快照（领 L40/INV-16 L191） | `snapshot,input_fingerprint,snapshot_version,comparison_plan_id,created_at` | `stale_at,stale_reason` | 库 §3.9.4 仅文字“禁止 UPDATE snapshot”；无机制 | **DB 列级 UPDATE 权限或守卫触发器（必须）** |
| VerificationItem | 十项逐项证据/核对结果（领 L35、§3.2 L63、INV-17 L192） | `task_id,item_code,found,excerpt,locator,archive_item_id,archive_value_snapshot,claim_snapshot,snapshot_version,text_match` | `disposition,manual_excerpt,disposition_note,disposed_by,disposed_at` | 库 §3.8.2 仅文字“证据快照不可变” | **DB 列级 UPDATE 权限或守卫触发器（必须）** |
| CommunicationVersion | 沟通历史版本，断言指向它（领 L33/§4.1 L97） | 全部（`record_id,version_no,content,change_type,created_by,created_at`） | 无 | 库 §3.6.2 无机制 | **DB 权限 SELECT/INSERT only（建议）** |
| ViewingObservation | 现场观察原文（领 L31/§4.1 L98） | 全部（`viewing_record_id,content,observed_at,created_at`） | 无 | 库 §3.5.2 无机制 | **DB 权限 SELECT/INSERT only（建议）** |
| SourceAssertion | 来源独立陈述（领 L25/INV-05 L180/INV-07 L182） | `item_id,source_type,carrier,content_*,excerpt`（删除时清空除外） | `source_status,excerpt,superseded_by` | 库 §3.4.4 仅 CHECK；无列级权限 | **应用服务列级校验；可选列级权限（建议）** |
| InformationHistory | 统一变更日志（领 L26/G5-08） | 全部 | 无 | 库 §3.4.5 仅文字“只 INSERT” | **DB 权限 SELECT/INSERT only 或触发器（必须/建议）** |
| ComparisonSummary | 摘要独立附属记录（流 §6.4 L441；库 §3.9.5） | 全部（`result_id,summary_text,model,prompt_version,created_at`） | 无 | 库 §3.9.5 仅文字“重新生成新增” | **DB 权限 SELECT/INSERT only（建议）** |
| IssueLog | 问题处理追加（领 L37） | 全部（`issue_id,content,actor_user_id,created_at`） | 无 | 库 §3.7.3 无机制 | **DB 权限 SELECT/INSERT only（建议）** |
| AuditLog | 审计（库 §3.1.3/§7.4） | 全部 | 无 | 库 §7.4 文字“仅 INSERT” | **DB 权限 SELECT/INSERT only（建议）** |

**推荐机制**
- 首选 **PostgreSQL 角色列级权限**：应用角色对追加表仅 `SELECT/INSERT`；对 `comparison_results` 仅 `UPDATE(stale_at,stale_reason)`；对 `verification_items` 仅处置字段 `UPDATE`；迁移角色拥有 DDL。SQLAlchemy 只更新变更字段，列级权限可工作。
- 若单角色部署，使用 `BEFORE UPDATE OR DELETE` 触发器/列守卫；仅对核心对象（comparison_results、verification_items、information_history）必须，其余按成本选择。
- **不**给所有表统一加触发器；按对象/字段性质。

**修改范围**：库 §7.4、§3.8.2、§3.9.4/§3.9.5、§3.6.2、§3.5.2、§3.4.5、§4.2；无表结构变更。

---

## C. 关键设计信息整理

### C1 AgentJob 状态与重试

| 状态 | 进入 | 终态 | attempt/租约 |
|---|---|---|---|
| queued | 创建；重试到期；人工重置 | 否 | attempt 保留；next_attempt_at 可选 |
| running | 原子领取 | 否 | worker_id/lease_expires_at 非空；attempt+1 |
| succeeded | 业务写入同事务提交 | 是 | finished_at |
| failed | 达 max 或不可重试 | 是（可人工重置） | finished_at；清租约 |
| needs_manual | 可人工修复 | 是（可重新入队） | finished_at/清租约 |
| cancelled | 目标删除（系统） | 是 | 清租约 |

推荐：`max_attempts`=总执行次数（含首次），默认 3；退避 30/60；第三次失败终止；120 仅 max≥4。回收：`running+expired+attempt>=max`→failed；领取只选 `attempt<max`；置回 queued/终态清租约；业务写入＋job=succeeded 同事务。

### C2 材料删除顺序（推荐）

1. DB 事务：锁材料→`deleted_at/content_deleted_at`；清 `content_text/parsed_text/storage_key`；`material_links` 活跃 link 置 `unlinked_at`；`source_assertions` 置 deleted/摘录 NULL；插入 `cleanup_material_file` 任务；提交。
2. Worker 提交后：领取清理任务→删除物理文件（不存在=成功）→job succeeded；失败重试→needs_manual＋告警。
3. 只删 `storage_key` 对应文件；`UNIQUE(storage_key)` 保证不共享；P0 不做物理去重。

### C3 跨表追溯关系核查表

| 关系 | 推荐 |
|---|---|
| baseline→assertion 同 item | **复合唯一＋复合 FK** |
| claim→item/assertion 同 item/property | **应用事务校验**＋巡检；`UNIQUE(origin_claim_id)` |
| difference join→同 item | **join 表 `item_id`＋双复合 FK** |
| verification archive→同 property | 应用校验＋巡检（可选复合 FK） |
| comparison property→同 plan | 应用校验＋巡检（可选复合 FK） |
| material/issue links 多态 | 统一服务＋孤儿巡检（不拆表） |

巡检 SQL：baseline/差异/入档/核对/比较/孤儿 link；见上一轮自检报告 §6。

### C4 幂等键职责

| 键 | 归属 | 目的 | 是否含 job_id | 唯一性 |
|---|---|---|---|---|
| `enqueue_key` | `agent_jobs` | 建任务幂等（A） | 否 | 全局唯一 |
| `write_key` | assertions/claims | 同 job 重试写入幂等 | 是 | `(agent_job_id,dedupe_key)` 唯一 |
| `content_key`/`dedupe_key` | assertions/claims | 跨任务业务去重/对齐（B） | 否 | 按来源/内容唯一或索引 |
| `content_hash` | claims | 同源内容二次防线 | 否 | 按版本/观察部分唯一 |

### C5 不可变对象保护

见 B5 表；核心必须：ComparisonResult（仅 stale 可更新）、VerificationItem（仅处置字段可更新）、InformationHistory（只 INSERT）；其余建议角色权限；SourceAssertion 内容不变、状态可变。

---

## D. 修改影响清单（暂不执行）

| 文档 | 章节 | 原因 | 涉及内容 |
|---|---|---|---|
| 阶段二 | §6.5.5 L345–351 | 重试语义/退避 | 明确总次数=3、退避 30/60；120 仅 max≥4 |
| 阶段二 | §6.5.6 L353–358 | 键命名冲突 | `job_dedupe_key`→`write_key`（job 内）/`enqueue_key`（建任务）；`content_key`→`dedupe_key`；区分三键 |
| 阶段二 | §6.5.1/§6.5.4 | 维护任务 | 说明 `agent_jobs` 可承载 `cleanup_material_file` 或另设维护表 |
| 阶段三 | S2 L82–91 | 材料删除流程缺失 | 补“删除→墓碑＋清理任务→Worker 删文件”步骤 |
| 阶段三 | §5.0 L258–285 | 键/重试 | `retry ≤3` 改为总次数语义；`job_dedupe_key` 命名同步 |
| 阶段三 | §6.3 L420–433 | 键命名 | `content_key`/`job_dedupe_key` 与阶段二/四统一 |
| 阶段三 | §8.1 L470 | 重试 | 退避 30/60/120 与总次数一致 |
| 阶段四 | §3.4.1 L236–264 | 文件删除事务 | 改为“DB 墓碑＋清理任务；提交后删文件”；`materials` 唯一 `storage_key` |
| 阶段四 | §3.10.1 L689–727 | 任务类型/键/重试 | `task_type` 加 `cleanup_material_file`；`job_dedupe_key`→`enqueue_key`；重试文本 |
| 阶段四 | §3.4.4 L321–357 | 追溯/键 | `UNIQUE(id,item_id)`；`dedupe_key` 语义；`UNIQUE(agent_job_id,dedupe_key)` |
| 阶段四 | §3.4.3 L283–319 | 基线 | 复合 FK `(baseline_assertion_id,id)` |
| 阶段四 | §3.4.6/§3.4.7 L380–413 | 差异 | `UNIQUE(id,item_id)`；join 加 `item_id`＋双复合 FK |
| 阶段四 | §3.6.3 L481–519 | 入档链/键 | 应用事务三校验；`dedupe_key` 语义 |
| 阶段四 | §3.8.2 L587–616 | 不可变 | 证据字段列级保护；仅处置字段可更新 |
| 阶段四 | §3.9.4/§3.9.5 L654–685 | 不可变 | 快照列级保护；摘要只增 |
| 阶段四 | §7.1 L885–910；§7.4 L935–939 | 事务/权限 | 清理任务；追加/不可变权限或触发器 |
| 阶段四 | §5 L808–837 | 生命周期 | 材料删除顺序；清理任务；删除顺序 |
| 阶段一 | — | 无 | INV-04/05/13/16/19 不变；B′/C6 不变 |

---

## E. 待确认事项

**无新增项目组业务决策。** 以下为技术默认值，项目组可按偏好调整，但不影响业务规则：

1. 重试采用“总执行 3 次（含首次）”还是“3 次重试（总 4 次）”：推荐前者（与阶段二“含首次”一致）；后者仅改 `max_attempts=4` 与退避 30/60/120。
2. `agent_jobs` 作为统一后台任务表（Agent＋维护）还是新增 `maintenance_jobs`：推荐复用，避免重复租约/重试逻辑。
3. 不可变保护用角色列级权限还是触发器：推荐角色权限；单角色部署时用触发器。
4. 是否要求手动重新提取必须带 `Idempotency-Key`：推荐要求（API 契约），否则服务端只能生成新 key，双击可能重复建任务。

B′ 材料替换、C6 比较映射不受五项修复影响，保持既有待确认状态；本次不重开。

**结论**：五项均有正式依据且需处理；第 2、3 项改表结构，第 4 项改字段命名/语义，第 1、5 项改文档/权限；阶段二、三需同步第 1、2、4 项。完成这些后可进入数据库方案定稿与阶段五接口设计。
