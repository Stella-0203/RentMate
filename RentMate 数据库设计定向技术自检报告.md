# RentMate 数据库设计定向技术自检报告

**审查对象**：`RentMate 数据库设计方案_阶段四.md`（2026-11-20，29 表）。
**审查依据**：阶段一领域模型、阶段二架构（任务队列 §6.5、五层校验 §7.4）、阶段三流程与 Agent 设计、阶段四方案。
**性质**：只读技术自检；不修改数据库方案、不写代码/迁移；推荐项不代表项目组已确认。

---

## 1. 总体结论

**当前方案结构完整、与领域/架构基本一致，但暂不具备定稿条件。** 存在 **5 项必须修复**（均为设计/约束层，不改已确认业务规则）：

1. AgentJob 重试次数与退避语义不一致；
2. 材料物理文件删除被写入数据库事务，无法原子回滚；
3. 基线断言、差异来源缺少复合外键，追溯链只能靠应用层；
4. `job_dedupe_key` 未区分“请求重试”与“用户主动重新提取”，可能误拦或重复；
5. 核心不可变对象（信息历史、比较快照、核对证据）仅文字声明，无 DB 级保护。

另 3 项为**建议修复/实现约定**（十项初始化事务、MaterialLink 服务与巡检、其余不可变对象保护）。**无需新增项目组业务决策**；B′、C6 仍为既有待确认事项，不影响本次自检结论。完成 5 项必须修复后可定稿。

---

## 2. 逐项分析

### 2.1 AgentJob 重试次数语义

**当前设计**（§3.10.1 L689–727；§7.1 L885–910）：
- `max_attempts` 默认 3；`attempt` 初始 0，每次领取 +1；`CHECK attempt <= max_attempts`。
- 领取条件：`queued` 到期，或 `running` 租约过期且 `attempt < max_attempts`。
- 退避写为 30/60/120 秒；回收时 `attempt >= max_attempts` 置 failed。

**问题判断**：**真实存在（语义/文档不一致，非结构缺陷）**。按当前逻辑，`max_attempts=3` 表示**总执行次数 3 次（含首次）**：attempt=1、2、3；失败后仅在 attempt<3 时重试，因此只发生两次重试（30s、60s），**120s 永不使用**。若本意是“3 次重试”，应设 `max_attempts=4`（总执行 4 次）并使用 30/60/120。

**影响场景**：实现者按 30/60/120 以为有 3 次重试，实际第 3 次执行后即终止；或把 `max_attempts` 理解为重试次数而设 3，导致总执行 4 次与 CHECK/回收逻辑冲突。

**现有保障**：CHECK、领取条件、回收逻辑能防止超过 `max_attempts` 的执行；缺的是“总次数 vs 重试次数”的明确定义与退避表匹配。

**缺口**：字段语义、退避序列、阶段二“最大 3 次（含首次）”三者未统一。

**推荐方案**：采用**总执行次数**语义：`max_attempts`＝最多执行次数（含首次），默认 3；`attempt`＝已开始的执行次数（1..3）；仅当 `attempt < max_attempts` 时可重试；退避 30s（第 1 次失败后）、60s（第 2 次失败后）；第 3 次失败直接 `failed`/`needs_manual`。120s 仅当 `max_attempts >= 4` 时使用。置回 queued 时清空租约；终态写 `finished_at`。

**修改必要性**：**必须修改设计文本**（§3.10.1、§7.1、阶段二 §6.5 的 30/60/120 表述）；无表结构变更。

---

### 2.2 Material 物理文件删除与数据库事务

**当前设计**（§3.4.1 L236–264）：材料删除“同一事务内”置墓碑、清空 `content_text/parsed_text/storage_key`、**删除物理文件**、解除 `material_links`、将 `source_assertions` 置 deleted/摘录清空。

**问题判断**：**确定缺陷**。数据库事务无法回滚文件系统/对象存储的删除；“同一事务内删除文件”在技术上不成立。

**影响场景**：
- DB 提交成功、文件删除失败：材料已墓碑、路径已清空，但文件残留在存储中（隐私/存储泄漏），且无法再从 DB 定位清理。
- 文件已删除、DB 事务回滚：材料仍是活跃状态、路径仍指向已删除文件，用户预览失败、提取任务失败。
- 共享 `storage_key` 被其他材料引用时误删（当前无 `storage_key` 唯一约束）。

**现有保障**：DB 墓碑/清除/解链/断言更新可在同一事务；文件删除无可靠保障；无 post-commit 清理任务。

**缺口**：缺少“DB 提交后可靠清理文件”的机制；缺少 `storage_key` 唯一性/引用保护。

**推荐方案**：
1. **DB 事务只做**：墓碑、清空内容字段、解除 link、标记断言 deleted、**插入一条清理任务**（复用 `agent_jobs`，`task_type='cleanup_material_file'`，`target_type='material'`，`target_id=material_id`，`payload={storage_key}`，`job_dedupe_key=hash('cleanup_material_file',material_id,deleted_at)`）；提交。
2. **Worker 在提交后**领取清理任务，删除物理文件；文件不存在视为成功（幂等）；瞬时失败按 §2.1 重试；最终 `needs_manual` 并告警。
3. DB 事务失败→清理任务未入队→文件保留、数据一致；文件删除失败→DB 已墓碑、任务重试，不阻塞用户。
4. `materials` 增加 `UNIQUE(storage_key) WHERE storage_key IS NOT NULL`；P0 不做物理文件去重（即使 checksum 相同也各存一份），避免误删共享文件。
5. `agent_jobs.task_type` CHECK 增加 `cleanup_material_file`；`target_type` 已有 `material`；worker 增加分支；无需新表。

**修改必要性**：**必须修改**（§3.4.1 删除语义、§3.10.1 任务类型、§5 生命周期、§7 事务）；表结构：`materials` 唯一索引、`agent_jobs` CHECK 值。

---

### 2.3 跨表追溯关系与一致性约束

**当前设计**：
- `information_items.baseline_assertion_id → source_assertions.id`；`source_assertions.item_id → information_items.id`（§3.4.3/§3.4.4）。
- `extracted_claims.resulting_item_id/_assertion_id → information_items/source_assertions`；`source_assertions.origin_claim_id → extracted_claims`（§3.6.3、§3.4.4）。
- `difference_record_assertions(difference_id, assertion_id)`；`difference_records.item_id`、`source_assertions.item_id`（§3.4.6/§3.4.7）。
- `verification_items.archive_item_id → information_items`；`verification_tasks.property_id`（§3.8）。
- `comparison_plan_properties(comparison_plan_id, property_id)`；计划与房源各有 `plan_id`（§3.9）。

**问题判断**：**真实存在（核心追溯关系缺 DB 级归属约束）**。普通 FK 只保证“记录存在”，不能保证：
- baseline 断言属于同一 `item_id`；
- 差异关联的断言与差异属于同一 `item_id`；
- 入档断言的 `item_id` 等于 claim 的 `resulting_item_id`；
- 核对档案项属于同一 `property_id`；
- 参与比较的房源属于同一 `plan_id`。

**影响场景**：应用层 bug、并发写入、手工 SQL、迁移脚本把 A 信息项的断言挂到 B 的基线；差异记录关联了另一信息项的断言；核对项引用其他房源档案；比较方案混入其他计划房源。追溯链“看起来有 FK”，实际语义错误。

**现有保障**：应用服务在同一事务写入时校验（部分未明示）；`source_assertions.origin_claim_id` 有唯一约束；无复合 FK；无巡检。

**缺口**：缺复合唯一键/复合外键；缺一致性巡检。

**推荐方案**：
1. **必须（DB）基线断言**：`source_assertions` 增加 `UNIQUE(id,item_id)`；`information_items` 增加复合 FK `(baseline_assertion_id,id) REFERENCES source_assertions(id,item_id) DEFERRABLE INITIALLY DEFERRED`。
2. **必须（DB）差异来源**：`difference_records` 增加 `UNIQUE(id,item_id)`；`difference_record_assertions` 增加 `item_id uuid NOT NULL`，并加两条复合 FK：`(difference_id,item_id)→difference_records(id,item_id)`、`(assertion_id,item_id)→source_assertions(id,item_id)`；保留 `UNIQUE(difference_id,assertion_id)`。
3. **建议（应用事务）入档链**：同事务校验 `assertion.item_id = claim.resulting_item_id`、`assertion.origin_claim_id = claim.id`、`item.property_id = claim.property_id`；不满足则回滚。`UNIQUE(origin_claim_id)` 已保证一条目一条断言，但不足以保证 item 对应。
4. **建议（应用事务/巡检）核对与比较**：校验 `archive_item.property_id = task.property_id`；校验每个参与房源 `property.plan_id = comparison_plan.plan_id`。若愿增加成本，可给 `verification_items` 加 `property_id` 并做复合 FK；`comparison_plan_properties` 加 `plan_id` 并做复合 FK。P0 先应用校验＋巡检，避免表结构膨胀。
5. **巡检**：定期 SQL 检查 baseline/差异/入档/核对/比较的归属不一致（见 §4.3）。

**修改必要性**：**必须修改**基线断言与差异关联（DB 约束）；入档/核对/比较为**建议修复**（应用事务＋巡检）。不改业务规则。

---

### 2.4 VerificationItem 十项初始化完整性

**当前设计**（§3.8.2 L587–616）：`UNIQUE(task_id,item_code)`，`item_code CHECK (十项)`；`completed_at` 在十项均处置后置位。

**问题判断**：**真实存在（初始化完整性无 DB 保证）**。`UNIQUE` 只保证每项最多一次，不保证十项全部存在。

**影响场景**：任务创建时插入部分项后提交（例如循环插入中途异常），任务可见但缺项；`completed_at` 永不置位；合同核对页面缺项；后续重试可能重复/补不齐。

**现有保障**：唯一约束防重复；无“恰十行”约束；无初始化事务说明。

**缺口**：任务创建事务未明确；无计数校验/初始化状态。

**推荐方案（P0 最简）**：
- 在**同一事务**内：插入 `verification_tasks`；用固定十项常量 `INSERT ... VALUES (10 行) ON CONFLICT (task_id,item_code) DO NOTHING`；`SELECT count(*)` 必须=10，否则抛错回滚；提交后任务才可见。
- 重试/重复提交：同一 `task_id` 再执行插入，`ON CONFLICT DO NOTHING`＋count=10，幂等。
- `completed_at` 仅在十项处置均非 pending 时由应用置位（同一事务）。
- 不需要新状态列/触发器；加集成测试（创建即 10 行、故障注入回滚、重复提交不重复）。

**修改必要性**：**建议修复（应用事务/实现规范）**；表结构不变，设计文本补充“创建事务必须一次初始化十项”。

---

### 2.5 AgentJob 幂等键与重新提取

**当前设计**（§3.10.1 L710/L725；§3.4.4 L355；§3.6.3 L517–518；§7.1 L910）：
- `agent_jobs.job_dedupe_key` 全局唯一；
- `source_assertions.dedupe_key`、`extracted_claims.dedupe_key` 唯一；
- `content_hash`＋部分唯一（按沟通版本/观察）。

**问题判断**：**真实存在（键生成语义未定义）**。若 `job_dedupe_key` 只由 `task_type+target_id` 生成，用户主动“重新提取”会被唯一键拦截；若把 job_id 放进业务 `dedupe_key`，同一 job 重试可防重，但用户新开一轮会产生重复候选。

**影响场景**：
- 同一材料用户点击“重新提取”→ 命中旧 job，返回旧结果，无法新一轮。
- 自动触发与手动触发共用 target-only key → 手动被自动 job 拦截。
- 新 job 的候选 dedupe 键含 job_id → 相同内容重复写入断言/条目。
- 网络超时重试与用户主动重提无法区分。

**现有保障**：三个唯一键能防“完全相同键”的重复；缺键生成规则；无法区分重试/新一轮。

**缺口**：任务级幂等、业务结果去重、提取轮次三者职责未分开。

**推荐方案**：
1. **任务级** `job_dedupe_key`＝逻辑请求幂等键：
   - 自动触发：`hash(task_type,target_type,target_id,target_version)`（材料用 `updated_at`/checksum；沟通用 `version_no`；观察/核对/比较用其创建时间或结果 id）。同一版本只建一个 job；新版本→新 key。
   - 手动触发：客户端每次动作带 `Idempotency-Key`（同一次点击的重试复用；新点击新 key）。未带时服务端生成 UUID；UI 需防抖/禁用按钮。**不得**只用 target_id。
2. **业务结果去重** `source_assertions.dedupe_key`＝`hash(item_id,source_type,carrier_ref,normalized_content,locator)`，**不含 job_id**；同一来源同一内容只一条断言；新来源/新版本→新键。
3. `extracted_claims.dedupe_key`＝`hash(property_id,source_type,carrier_ref,claim_type,normalized_content,locator)`，**不含 job_id**；`content_hash`＋按版本/观察的部分唯一作为第二道防线。
4. 新 job 重跑同一来源：业务键命中→复用已有断言/条目，不重复建；job 可 `succeeded` 且新增 0 条，UI 提示“无新信息”。
5. 与阶段三一致：材料上传/沟通新版本自动→版本键；观察整理/合同核对/比较摘要手动→Idempotency-Key；不冲突。

**修改必要性**：**必须修改设计文本/接口约定**（§3.10.1、§3.4.4、§3.6.3、§7.1）；表结构无需新增列（`dedupe_key` 语义改为来源证据键）。

---

### 2.6 MaterialLink 多态关联完整性

**当前设计**（§3.4.2 L266–281）：`target_type+target_id`，无目标 FK；应用校验目标存在且同计划；目标删除时应用置 `unlinked_at`；部分唯一活跃引用；巡检文字仅有“定期完整性巡检”。

**问题判断**：**潜在风险，非确定缺陷**。P0 可接受多态，但需统一服务与巡检；否则可能孤儿 link、跨计划 link、目标删除后 link 仍活跃。

**影响场景**：手工/异常写入指向不存在或他计划对象；房源/沟通/看房/核对/问题删除（含演示重置）未解链；材料详情显示错误对象。

**现有保障**：部分唯一、`unlinked_at`、材料删除时解链（§3.4.1）；无统一服务/巡检实现。

**缺口**：缺统一 `MaterialLinkService`；缺目标删除钩子；缺巡检查询。

**推荐方案**：
- 单一 `MaterialLinkService`：`link(material,target)`（校验同计划/类型/存在）、`unlink(link)`、`on_target_deleted(target_type,target_id)`、`on_material_deleted(material_id)`；所有模块只经此服务。
- 巡检：对每种 target_type 左连接目标表，报告 `target_id` 不存在或 `plan_id` 不一致的活跃 link；不自动删，人工/修复脚本处理。
- P0 保持多态，不拆 5 张表；收益/成本比较见原方案 §2.2。

**修改必要性**：**建议修复（应用服务＋巡检）**；表结构不变。

---

### 2.7 InformationHistory 只追加约束

**当前设计**（§3.4.5 L359–378；§7.4 L935–939）：文字规定“只 INSERT”；应用层约定；无 DB 权限/触发器说明。

**问题判断**：**真实存在（无机制保障）**。应用 bug 或手工 SQL 可 UPDATE/DELETE 历史。

**影响场景**：历史被改写，审计/追溯失真；与 G5-08“统一历史机制”冲突。

**现有保障**：仅代码约定；无 DB 级。

**缺口**：无权限/触发器。

**推荐方案（P0 低成本）**：
- 优先**数据库角色权限**：应用角色对 `information_history` 仅 `SELECT/INSERT`；迁移角色拥有 DDL。Docker Compose 初始化两个角色即可。
- 若单角色部署：对 `information_history` 加 `BEFORE UPDATE OR DELETE` 触发器抛异常（一个函数+一个触发器，成本低）。
- 集成测试：尝试 UPDATE/DELETE 应失败。

**修改必要性**：**建议修复**（DB 权限/触发器；不改表结构）。对 P0 审计完整性重要，但不阻塞开发。

---

### 2.8 其他不可变对象的保护机制

**当前设计**：`ComparisonResult`（§3.9.4）、`VerificationItem` 证据快照（§3.8.2）、`CommunicationVersion`（§3.6.2）、`ViewingObservation`（§3.5.2）、`ComparisonSummary`（§3.9.5）均文字声明不可变/只增；§7.4 仅列 `comparison_results`/history/issue_logs/audit 的权限/触发器方向，未覆盖全部；实际无 DDL/权限落地。

**问题判断**：**真实存在（“文字不可变、实际无保护”）**。需按对象字段区分。

| 对象 | 必须不可变字段 | 允许更新字段 | 推荐保护 |
|---|---|---|---|
| information_history | 全部 | 无 | 应用角色 SELECT/INSERT；或触发器 |
| comparison_results | `snapshot,input_fingerprint,snapshot_version,comparison_plan_id,created_at` | `stale_at,stale_reason` | 列级 UPDATE 权限或守卫触发器 |
| verification_items | `task_id,item_code,found,excerpt,locator,archive_item_id,archive_value_snapshot,claim_snapshot,snapshot_version` | `text_match,disposition,manual_excerpt,disposition_note,disposed_by,disposed_at` | 列级 UPDATE 权限或守卫触发器 |
| communication_versions | 全部 | 无 | SELECT/INSERT only |
| viewing_observations | 全部 | 无 | SELECT/INSERT only |
| comparison_summaries | 全部 | 无 | SELECT/INSERT only |
| issue_logs | 全部 | 无 | SELECT/INSERT only（建议） |
| source_assertions | `content_*,excerpt`（删除时清空除外）、`item_id,source_type,carrier` | `source_status,excerpt,superseded_by` | 应用服务列级校验；可选列级权限 |

**影响场景**：ORM 误更新整行、迁移脚本、手工 SQL 覆盖快照；比较结果/核对证据失真。

**现有保障**：应用层约定；`comparison_results` 文字“只允许 stale 更新”；无 DB 强制。

**缺口**：无权限/触发器/列级约束。

**推荐方案**：
- **必须**：`comparison_results`、`verification_items` 证据字段、`information_history` 的 DB 级保护（列级权限或触发器）。
- **建议**：`communication_versions`、`viewing_observations`、`comparison_summaries`、`issue_logs` 用应用角色 SELECT/INSERT only。
- 优先列级权限（PostgreSQL 支持 `GRANT UPDATE(col,...)`），避免大量触发器；单角色部署时用守卫触发器。
- SQLAlchemy 只更新被修改字段（unit of work），列级权限可工作；禁止 `UPDATE` 全列。

**修改必要性**：**必须修复（核心三类）**；其余建议。无表结构变更。

---

## 3. 问题分级

| 级别 | 事项 | 是否改表 | 说明 |
|---|---|---|---|
| **必须修复** | 2.1 重试语义/退避 | 否 | 统一总次数=3、退避 30/60；120 仅 max≥4 |
| **必须修复** | 2.2 文件删除事务 | 是（`materials` 唯一 storage_key；`agent_jobs` task_type） | 改为“DB 墓碑＋清理任务；提交后删文件” |
| **必须修复** | 2.3 基线/差异复合约束 | 是（复合唯一/外键、join 表 item_id） | 保证追溯链同 item |
| **必须修复** | 2.5 幂等键语义 | 否（改键定义/接口） | 区分请求重试、新轮次、业务去重 |
| **必须修复** | 2.8 核心不可变保护 | 否（权限/触发器） | comparison_results/verification_items/history |
| **建议修复** | 2.4 十项初始化事务 | 否 | 同事务插 10 行＋count 校验 |
| **建议修复** | 2.6 MaterialLink 服务/巡检 | 否 | 统一服务＋孤儿巡检 |
| **建议修复** | 2.7 History 只追加保护 | 否（权限/触发器） | 优先角色权限 |
| **建议修复** | 2.8 其余不可变对象 | 否 | 版本/观察/摘要/日志 |
| **可接受约定** | 入档/核对/比较的跨表归属 | 否 | 应用事务校验＋巡检；可选复合 FK |
| **暂不处理** | B′/C6 | — | 既有待确认，不影响本次 |

---

## 4. 必须修改的数据库设计内容（具体位置）

### 4.1 `materials`（§3.4.1）
- 增加 `UNIQUE(storage_key) WHERE storage_key IS NOT NULL`（P0 不做物理文件去重）。
- 删除语义改为：DB 事务只墓碑/清空/解链/断言 deleted＋**插入 `cleanup_material_file` 任务**；物理文件由 Worker 提交后删除。
- 更新 §5 生命周期表述，删除“同一事务内物理文件删除”。

### 4.2 `agent_jobs`（§3.10.1）
- `task_type` CHECK 增加 `cleanup_material_file`；`target_type` 已含 `material`。
- `payload` 存 `{material_id, storage_key}`；`job_dedupe_key=hash('cleanup_material_file',material_id,deleted_at)`。
- 重试语义：`max_attempts`=总执行次数（含首次），默认 3；退避 30/60；120 仅 max≥4（§7.1 同步）。
- 清理任务复用租约/重试/幂等；worker 增加分支。

### 4.3 `information_items` / `source_assertions`（§3.4.3/§3.4.4）
- `source_assertions` 增加 `UNIQUE(id,item_id)`。
- `information_items` 增加复合 FK `(baseline_assertion_id,id)→source_assertions(id,item_id)` DEFERRABLE。
- `source_assertions.dedupe_key` 定义为来源证据键（不含 job_id）；`UNIQUE(origin_claim_id)` 保留。

### 4.4 `difference_records` / `difference_record_assertions`（§3.4.6/§3.4.7）
- `difference_records` 增加 `UNIQUE(id,item_id)`。
- `difference_record_assertions` 增加 `item_id uuid NOT NULL`；两条复合 FK 指向 `difference_records(id,item_id)` 与 `source_assertions(id,item_id)`；保留 `UNIQUE(difference_id,assertion_id)`。
- 部分唯一 `UNIQUE(item_id) WHERE status='open'` 保留。

### 4.5 `extracted_claims`（§3.6.3）
- `dedupe_key` 定义为来源证据键（不含 job_id）；`content_hash` 部分唯一保留。
- 入档应用事务增加三条校验：`assertion.item_id=resulting_item_id`、`assertion.origin_claim_id=claim.id`、`item.property_id=claim.property_id`；不满足回滚。
- `contract_eligible` 仍不建列（D-100 派生）。

### 4.6 `verification_items` / `comparison_results`（§3.8.2/§3.9.4）
- 增加列级 UPDATE 权限/守卫触发器：`verification_items` 仅处置字段可更新；`comparison_results` 仅 `stale_at/stale_reason` 可更新。
- `information_history` 仅 SELECT/INSERT。
- 具体不可变字段见 §2.8 表。

### 4.7 文档/接口约定（不改表）
- 十项初始化事务（§3.8.1/§3.8.2）。
- MaterialLink 统一服务/巡检（§3.4.2）。
- 幂等键生成规则（§3.10.1、§3.4.4、§3.6.3、§7.1）。
- 一致性巡检 SQL（见 §6）。

---

## 5. 可通过实现规范解决、无需改表的事项

1. **十项初始化**：任务＋10 行同一事务；`ON CONFLICT DO NOTHING`＋count=10；失败回滚。
2. **入档链校验**：claim→item/assertion 三条校验；同一事务。
3. **核对/比较归属**：`archive_item.property_id=task.property_id`；`property.plan_id=comparison_plan.plan_id`；应用校验＋巡检。
4. **MaterialLink**：统一服务＋目标删除钩子＋孤儿巡检。
5. **幂等键**：按 §2.5 公式生成；手动接口要求 `Idempotency-Key`；UI 防抖。
6. **`completed_at`**：十项处置均非 pending 时置位；同一事务。
7. **`stale_at`**：输入变化时条件更新；不碰 snapshot。
8. **追加/不可变**：应用角色权限或触发器；SQLAlchemy 只更新允许列。
9. **巡检**：定期运行 §6 查询，发现孤儿/错归属。

---

## 6. 一致性巡检建议（SQL 逻辑，不写迁移）

| 检查 | 逻辑 |
|---|---|
| baseline 归属 | `information_items i JOIN source_assertions s ON s.id=i.baseline_assertion_id WHERE s.item_id<>i.id` |
| 入档链 | `extracted_claims c JOIN source_assertions s ON s.id=c.resulting_assertion_id WHERE c.disposition='archived' AND (s.item_id<>c.resulting_item_id OR s.origin_claim_id<>c.id)` |
| 差异归属 | `difference_record_assertions d JOIN difference_records r ON r.id=d.difference_id JOIN source_assertions s ON s.id=d.assertion_id WHERE r.item_id<>s.item_id`（加复合 FK 后应为 0） |
| 核对归属 | `verification_items vi JOIN verification_tasks vt ON vt.id=vi.task_id JOIN information_items i ON i.id=vi.archive_item_id WHERE i.property_id<>vt.property_id` |
| 比较归属 | `comparison_plan_properties cp JOIN comparison_plans c ON c.id=cp.comparison_plan_id JOIN properties p ON p.id=cp.property_id WHERE p.plan_id<>c.plan_id` |
| 孤儿 MaterialLink | 按 target_type 左连接各目标表，`target_id` 不存在或 plan 不一致 |
| 孤儿 issue_links | 同上 |
| 任务幂等 | `agent_jobs` 重复 `job_dedupe_key`（唯一约束已防）；候选重复 `dedupe_key` |
| 十项完整性 | `verification_tasks` 左连接 items，`count<>10` |
| 历史不可变 | 权限/触发器测试；尝试 UPDATE/DELETE 应失败 |

---

## 7. 其他重大问题

1. **`storage_key` 唯一性**：当前无唯一约束；若未来按 checksum 共享物理文件，删除会误删。P0 建议一材料一文件＋唯一索引；若坚持去重，需引用计数/独立文件表（P1）。
2. **`asserted_by` 语义**：当前 FK users，易被理解为“陈述者”；实际来源身份由 `source_type`/载体表达，`asserted_by` 是录入者。建议注释/文档明确，避免误用。
3. **`comparison_results.stale_at` 并发**：多请求同时标记过期；用条件更新（`WHERE stale_at IS NULL`）即可，不碰 snapshot。
4. **`verification_tasks.completed_at`**：无 DB 保证十项均处置；由应用在最后一次处置事务中检查 count(pending)=0 后置位；巡检补漏。
5. **`agent_jobs` 清理任务与 Agent 任务混用**：表名/职责略宽；P0 可接受，文档注明该表为“统一后台任务表（Agent＋维护）”；若团队介意，可重命名为 `background_jobs`（迁移成本低，但非必须）。
6. **`information_items.value_*` 与断言内容**：受控冗余已说明；确保只经状态机写入，不提供独立编辑入口（否则追溯/一致性风险）。

---

## 8. 结论与定稿条件

- **当前不具备立即定稿条件**：完成 §4 的 5 项必须修复（重试语义、文件删除/清理任务、基线/差异复合约束、幂等键语义、核心不可变保护）后可定稿。
- **无需项目组新决策**：以上均为技术/约束修正，不改 D-100、三维状态、材料/来源规则；B′、C6 仍为既有待确认，不影响本自检。
- **建议修复项**可在开发前落实到实现规范（十项事务、MaterialLink 服务、巡检、权限/触发器），不阻塞数据库结构定稿。
- 完成必须修复后，方案可支撑阶段五接口设计与实际编码。
