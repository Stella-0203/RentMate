# 数据库五项问题——关键设计方案审查材料

> **历史材料，不作为当前开发依据。** 本文含已被撤销的建议（如"给 `source_assertions` 增加 `UNIQUE(agent_job_id, dedupe_key)`"），该建议已由《数据库定稿前局部问题核查补充报告》§1.1 判定冗余并撤销。施工以阶段四定稿为准。

**日期**：2026-11-21
**性质**：只读设计材料；不修改正式文档；推荐方案不代表项目组已确认决定。
**定位**：只讲“怎么改”，不重复论证问题是否存在；原文依据保留最小必要引用。
**引用**：阶段一“领”，阶段二“架”，阶段三“流”，阶段四“库”。

---

## 1. AgentJob 重试次数语义

### 1.1 原文依据

- 架 §6.5.5 L347：“最大 3 次（含首次）；`next_attempt_at` 指数退避 30s、60s、120s（上限 5 分钟）。”
- 流 §5.0 L266：“失败路径：retry ≤3（30/60/120s）→ failed / needs_manual。”
- 库 §3.10.1 L710/L722：`max_attempts` 默认 3；`CHECK attempt >= 0 AND max_attempts >= 1 AND attempt <= max_attempts`；§7.1 L907：“可重试错误置回 `queued`＋`next_attempt_at`（30/60/120s）。”

### 1.2 推荐最终语义（总执行次数）

**`max_attempts`＝最大总执行次数（含首次），默认 3。** `attempt`＝已开始的执行次数，取值 1..3。实际执行 3 次、重试 2 次。退避只使用 **30s、60s**；第 3 次失败即终止。**120s 在 `max_attempts=3` 下永不使用**，应从 P0 文档删除，或明确“仅当 `max_attempts>=4` 时使用”。若项目组坚持“3 次重试”，则统一改为 `max_attempts=4`、退避 30/60/120；二者只能选一。

### 1.3 完整状态时序

| 阶段 | 触发 | attempt | 状态/动作 |
|---|---|---|---|
| 创建 | 自动/手动 | 0 | `queued`；`enqueue_key` 唯一；`next_attempt_at=null` |
| 首次领取 | Worker | 1 | `running`；`worker_id`、`lease_expires_at=now()+5min`；执行 |
| 成功 | 结果落库 | 1 | `succeeded`；`finished_at`；清租约；业务写入同事务 |
| 可重试失败（attempt=1） | 超时/429/5xx/空响应 | 1 | `queued`；`next_attempt_at=now()+30s`；清租约 |
| 第 2 次领取 | 到期 | 2 | `running`；执行 |
| 可重试失败（attempt=2） | 同上 | 2 | `queued`；`next_attempt_at=now()+60s`；清租约 |
| 第 3 次领取 | 到期 | 3 | `running`；执行 |
| 第 3 次失败 | 任意错误 | 3 | `failed`（技术失败）或 `needs_manual`（可人工修复）；`finished_at`；清租约；不再重试 |
| 租约过期 | Worker 崩溃 | 未达 max | 其他 Worker 回收；`attempt+1`；继续；达 max 则 `failed` |
| 不可重试错误 | 401/403/配置/格式 | 当前 | `failed`/`needs_manual`；不重试 |

**租约回收规则**：Worker 每轮先 `reap_expired()`：`status='running' AND lease_expires_at<now() AND attempt>=max_attempts` → `failed`；领取 SQL 只选 `attempt<max_attempts`，避免把已耗尽任务再执行一次。置回 `queued` 或终态时清空 `worker_id/lease_expires_at`。

### 1.4 需要修改的内容

| 位置 | 修改 |
|---|---|
| 架 §6.5.5 L347 | “最大 3 次（含首次）”保留；退避改为 30/60；120 删除或标注 max≥4 |
| 架 §6.5.4 L340 | 回收规则保持 `attempt>=max→failed`；补充领取 `attempt<max` |
| 流 §5.0 L266 | `retry ≤3` 改为“总执行 3 次（含首次），退避 30/60” |
| 流 §8.1 L470 | 同步 |
| 库 §3.10.1 L710/L722 | 字段注释明确“总次数”；CHECK 不变 |
| 库 §7.1 L907 | 退避 30/60；120 标注 max≥4 |

无表结构变更。

---

## 2. 材料删除与物理文件清理

### 2.1 原文依据

- 领 §7 L166：“用户删除：文件/缓存/摘录删，候选记录与元数据留，未确认值按来源清除。”
- 领 §4.1 L96：材料删除→来源断言 deleted、摘录清空；§6 L146：“删材料解除全部当前 link、留历史元数据”；INV-04 L179。
- 流 S2 L82–91：仅上传/解析/自动建任务，**无删除步骤**；§6.3 L433：“材料删除→任务 `cancelled`（写入前检查目标存在性）”。
- 库 §3.4.1 L264：“**同一事务内**：…将 `material_links`…；将 `source_assertions`…；候选记录/元数据保留”；同段写“物理文件删除”。

### 2.2 推荐时序（DB 与文件分离）

**A. DB 事务提交前**
1. 锁材料（`SELECT … FOR UPDATE`；`WHERE deleted_at IS NULL` 幂等）。
2. 置 `deleted_at`、`content_deleted_at`。
3. 清空 `content_text/parsed_text/storage_key`。
4. 将 `material_links` 中该材料全部活跃引用置 `unlinked_at=now()`。
5. 将该材料的 `source_assertions` 置 `source_status='deleted'`、`excerpt=NULL`。
6. 插入清理任务（见 2.3）。
7. 提交。

**B. 提交时**
- 上述 DB 变更与清理任务**同一事务**提交；不执行文件操作。
- 若事务失败：材料仍活跃、link/断言未变、清理任务未入队、文件保留——一致。

**C. 提交后**
- Worker 领取清理任务，删除 `payload.storage_key` 对应物理文件。
- 文件不存在视为成功（幂等）；成功置 `succeeded`。
- 若文件仍存在且删除成功，任务结束；DB 已墓碑，无需回滚。

**D. 文件删除失败**
- 瞬时错误：任务 `queued`＋退避重试（沿用 AgentJob 重试规则）。
- 永久错误/达上限：`needs_manual`，告警；DB 保持墓碑，文件残留待人工清理。
- 不因文件失败回滚 DB；不回写材料。

**E. 清理任务重试**
- 同一 `enqueue_key` 唯一；重复删除同一 `storage_key` 幂等；文件缺失=成功。
- 任务重试不产生业务副作用（不写档案、不改断言、不改 link）。

### 2.3 清理任务：复用 `agent_jobs` vs 独立表

| 方案 | 结构 | 优点 | 缺点 | 推荐 |
|---|---|---|---|---|
| **复用 `agent_jobs`** | 新增 `task_type='cleanup_material_file'`；`target_type='material'`；`target_id=material_id`；`payload={storage_key}` | 复用租约/重试/回收/Worker/状态；不新增表/基础设施；P0 最省 | 表名“agent”语义变宽；Worker 需分支 | **推荐**：将 `agent_jobs` 定位为“统一后台任务表（Agent＋维护）”；如介意，后续重命名为 `background_jobs`（非 P0） |
| 独立 `maintenance_jobs` | 新表，复制状态/租约/重试字段 | 语义清晰；Agent 与维护分离 | +1 表/迁移；重复租约/重试/Worker 逻辑；维护两套 | 不推荐（3 人/3–4 周） |
| 仅 `materials.deleted_at` 扫描 | 不建任务，Worker 周期扫墓碑 | 无新表 | 无重试/状态/失败告警；易漏删；不可观测 | 不推荐 |

**结论**：复用 `agent_jobs`，新增任务类型；不引入第二套任务基础设施。

### 2.4 四项保证

| 要求 | 机制 |
|---|---|
| DB 墓碑不因文件失败回滚 | 文件删除在提交后；DB 事务不包含文件操作 |
| 清理任务不重复副作用 | `enqueue_key` 唯一；删除不存在文件=成功；任务状态幂等 |
| 不误删仍被引用文件 | `materials` 增加 `UNIQUE(storage_key) WHERE storage_key IS NOT NULL`；P0 不做物理文件去重（即使 checksum 相同也各存一份）；只删本材料 `storage_key` |
| 失败可恢复 | 重试/`needs_manual`＋告警；`payload` 保留 `storage_key`；人工可按 payload 删除 |

**未来去重**：若后续按 checksum 共享文件，需独立 `file_object`/引用计数表；P0 不引入。

### 2.5 需要修改的内容

| 位置 | 修改 |
|---|---|
| 库 §3.4.1 L264 | 删除语义改为“DB 墓碑＋清理任务；提交后 Worker 删文件”；`materials` 唯一 `storage_key` |
| 库 §3.10.1 L689–727 | `task_type` 增加 `cleanup_material_file`；`target_type` 已含 `material` |
| 库 §7.1/§7.2 | 清理任务复用租约/重试；事务边界 |
| 库 §5 L808–837 | 更新材料删除顺序与清理任务 |
| 架 §6.5.1/§6.5.4 | 说明任务表可承载维护任务（或注明统一后台任务） |
| 流 S2 L82–91 | 补“材料删除→墓碑＋清理任务→Worker 删文件”步骤 |

---

## 3. 跨表追溯关系与复合约束

### 3.1 关系核查表

| 关联关系 | 当前约束 | 当前缺口 | 推荐约束/校验 | 改表？ |
|---|---|---|---|---|
| `information_items.baseline_assertion_id` → `source_assertions.id`；`source_assertions.item_id` → `information_items.id` | 两个普通 FK；`baseline_assertion_id` DEFERRABLE | 不保证基线断言属于同一 `item_id` | **复合唯一＋复合 FK**：`source_assertions UNIQUE(id,item_id)`；`information_items FOREIGN KEY (baseline_assertion_id,id) REFERENCES source_assertions(id,item_id) DEFERRABLE INITIALLY DEFERRED` | **是**（仅加唯一约束/FK，不加列） |
| `difference_record_assertions(difference_id,assertion_id)`；`difference_records.item_id`；`source_assertions.item_id` | 两个普通 FK；`UNIQUE(difference_id,assertion_id)` | 不保证差异与断言属于同一 `item_id` | **join 表加 `item_id`＋双复合 FK**：`difference_record_assertions.item_id uuid NOT NULL`；`(difference_id,item_id)→difference_records(id,item_id)`；`(assertion_id,item_id)→source_assertions(id,item_id)`；`difference_records UNIQUE(id,item_id)`；保留 `UNIQUE(difference_id,assertion_id)` | **是**（加 `item_id` 列＋两个复合 FK） |
| `extracted_claims.resulting_item_id`、`resulting_assertion_id`；`source_assertions.origin_claim_id` | 两个普通 FK；`UNIQUE(origin_claim_id)` | 不保证断言属于该 item、`origin_claim_id=claim.id`、item 属于 claim.property | **应用事务校验**（同一事务）：`assertion.item_id=claim.resulting_item_id`；`assertion.origin_claim_id=claim.id`；`item.property_id=claim.property_id`；不满足回滚。`UNIQUE(origin_claim_id)` 保留 | 否（避免循环复合 FK 的复杂度） |
| `verification_items.archive_item_id` → `information_items.id`；`verification_tasks.property_id` | 普通 FK SET NULL | 不保证档案项与任务同 `property_id` | **应用事务校验**：`archive_item.property_id=task.property_id`；巡检补漏。可选：`verification_items` 加 `property_id`＋复合 FK（P0 不做） | 否（P0） |
| `comparison_plan_properties(comparison_plan_id,property_id)`；`comparison_plans.plan_id`；`properties.plan_id` | 复合 PK；两个 FK | 不保证房源与比较方案同 `plan_id` | **应用事务校验**：`property.plan_id=comparison_plan.plan_id`；巡检。可选：join 表加 `plan_id`＋复合 FK（P0 不做） | 否（P0） |
| `material_links` / `issue_links` 多态目标 | 无目标 FK；部分唯一/普通唯一 | 目标不存在、跨计划、目标删除后仍活跃 | **统一服务＋巡检**：`MaterialLinkService`/`IssueLinkService` 校验目标存在且同计划；目标删除时解链；孤儿巡检 | 否 |

### 3.2 为什么这样分工

- **基线/差异**：两张表都在同一 `item_id` 下，复合唯一/外键成本低、语义强，直接杜绝“A 项断言挂 B 项”。
- **入档链**：`extracted_claims ↔ source_assertions` 是循环引用且引用可空（pending/kept 时为空）；复合 FK 需 deferrable 三列组合，复杂且收益有限。应用入档在同一事务写 item＋assertion＋claim 三引用，三条校验即可；加巡检兜底。
- **核对/比较**：`archive_item_id`/`property_id` 由系统在生成时写入，非用户自由关联；P0 用应用校验＋巡检，避免给 `verification_items`/join 表增加冗余 `property_id`/`plan_id`。
- **多态 link**：拆 5 张表成本高；统一服务＋巡检足够 P0。

### 3.3 巡检（复合 FK 后仍需）

- 入档链：`assertion.item_id<>claim.resulting_item_id OR assertion.origin_claim_id<>claim.id`
- 核对：`item.property_id<>task.property_id`
- 比较：`property.plan_id<>comparison_plan.plan_id`
- 孤儿 link：按 target_type 左连接目标表；不存在/跨计划告警
- 基线/差异：复合 FK 后应为 0；保留查询作为回归。

---

## 4. AgentJob 幂等键拆分（重点）

### 4.1 当前冲突与“创建时无法计算 job_id”

- 架 §6.5.6 L355：`job_dedupe_key = hash(job_id + target_item_code + normalized_content + locator)`——**同一 job 内候选写入幂等键**，依赖已生成的 `job_id`。
- 流 §5.0 L261：**创建 AgentJob 时**传入 `job_dedupe_key`；此时尚无 `job_id`（或刚生成），公式无法成立。
- 库 §3.10.1 L710：`agent_jobs.job_dedupe_key` 唯一，**防重复建任务**——与架 §6.5.6 同名但语义相反；若按含 `job_id` 的公式，每个 job 值都唯一，永远无法防重复建任务。
- 即使应用预生成 UUID 再计算，含 `job_id` 的键也**天然每个 job 不同**，不能承担“建任务去重”。因此不是单纯“计算时机”问题，而是**同名不同义**。

### 4.2 三键定义（最小方案）

| 键 | 归属 | 解决的问题 | 生成 | 唯一/索引 | 生命周期 |
|---|---|---|---|---|---|
| **`enqueue_key`** | `agent_jobs`（重命名现 `job_dedupe_key`） | 同一次请求重复提交（场景 A） | 自动：`hash(task_type,target_type,target_id)`（目标本身已唯一：材料 id、沟通版本 id、核对/比较结果 id）；手动：客户端 `Idempotency-Key`；未带时服务端 UUID＋UI 防抖 | `UNIQUE(user_id,enqueue_key)` | 随 job 保留 30 天；job 清理后可重用（新请求新 key） |
| **`write_key`** | 不新增列；用 `(agent_job_id,dedupe_key)` | 同一 job 重试/双 Worker 重复写（场景 A 的结果写入） | `dedupe_key` 不含 job_id；`agent_job_id` 已有；唯一对等价于 `hash(job_id+content+locator)` | `UNIQUE(agent_job_id,dedupe_key) WHERE agent_job_id IS NOT NULL` | 随断言/条目；job 清理后仍保留 |
| **`content_key`＝`dedupe_key`** | `source_assertions`/`extracted_claims` | 跨 job 相同内容去重/对齐（场景 B/C） | `hash(property_id,item_code,source_type,carrier_ref,normalized_content,locator)`；claims 加 `claim_type` | `UNIQUE(dedupe_key)`（全局，键含来源）；claims 保留按版本/观察的 `content_hash` 部分唯一 | 随断言/条目；来源删除后仍保留（墓碑） |

**为什么 `dedupe_key` 同时承担 write 与 content？**
- `dedupe_key` 是**来源证据键**（含 property/item/source/carrier/content/locator），本身就是业务内容去重键。
- 同一 job 重试时，`(agent_job_id,dedupe_key)` 唯一即可防重复写，不需要额外 `write_key` 列。
- 不同 job 对同一来源同一内容重提取：`dedupe_key` 相同，`get_or_create` 复用；不会因 job 不同而重复。
- 不同来源（不同 material/version）相同内容：`dedupe_key` 含 `carrier_ref`，键不同→各建一条断言（补充来源，G2-09），正确。

### 4.3 三个场景

**场景 A：同一请求网络超时重复提交**
1. 客户端带 `Idempotency-Key=K`；服务端 `enqueue_key=K`（+user 作用域）。
2. 首次插入 job 成功；重试同 K → `UNIQUE(user_id,enqueue_key)` 冲突 → 返回已有 job，不新建。
3. 自动触发（材料/沟通版本）：`enqueue_key=hash(task_type,target_type,target_id)`；重复事件同样冲突→返回已有 job。

**场景 B：用户主动重新提取同一材料**
1. 新点击生成新 `Idempotency-Key=K2`；新 job（新 `enqueue_key`）。
2. Worker 重提取；每个候选的 `dedupe_key` 与旧断言相同（同材料、同 item、同 content、同 locator）。
3. `get_or_create` 命中旧断言/旧条目；不新建；job `succeeded`，新增 0 条；UI 提示“无新信息”。旧候选处置/历史不变（D-101）。

**场景 C：同一内容来自不同来源**
- 材料 A 与沟通版本 V 都说“月租 2500”；`dedupe_key` 含 `source_type`＋`carrier_ref`（material_id vs version_id），键不同。
- 两条断言分别创建，挂到同一信息项（或多来源）；用户看到两个来源；不合并为单值（G2-09）。

### 4.4 处理顺序与最小改动

1. 创建 job：算 `enqueue_key`→插入（id 由 DB/应用生成）→唯一约束防重。
2. Worker：领取→调用 Agent→L1–L3→对每个候选算 `dedupe_key`（不含 job_id）→`INSERT … ON CONFLICT (agent_job_id,dedupe_key) DO NOTHING`（同 job 幂等）→若 `dedupe_key` 已存在（跨 job）则复用/关联已有→业务写入＋job succeeded 同事务。
3. 业务内容去重：`dedupe_key` 唯一；`content_hash` 作为 claims 的同源二次防线。
4. 手动重提取：新 `enqueue_key`；业务键命中→0 新增；允许合法新一轮。

**字段/约束改动（最小）**：
- `agent_jobs.job_dedupe_key` → `enqueue_key`（重命名；`UNIQUE(user_id,enqueue_key)`）。
- `source_assertions`：`dedupe_key` 语义改为来源证据键；加 `UNIQUE(agent_job_id,dedupe_key) WHERE agent_job_id IS NOT NULL`；保留 `UNIQUE(dedupe_key)`。
- `extracted_claims`：同上；`content_hash` 部分唯一保留。
- 不新增 `write_key`/`content_key` 列；不引入请求表/提取轮次表。

**循环依赖解决**：`enqueue_key` 在插入前由目标/请求决定，不依赖 job_id；`write` 用已存在的 `agent_job_id`＋`dedupe_key`；`content` 只依赖来源/内容。没有任何键需要在 job 插入前计算 job_id。

### 4.5 与 DEC-1 自动/手动一致

- 自动（材料上传/沟通新版本）：`enqueue_key` 由 `target_type+target_id` 生成；每个材料/版本唯一；重复事件不重复建 job。
- 手动（观察整理/合同核对/比较摘要）：客户端 `Idempotency-Key`；同一点击重试复用；新点击新 job。
- 自动触发仅创建任务，不代表确认/入档（流 §10.2 L536），与三键无冲突。

---

## 5. 核心不可变对象保护机制

### 5.1 对象级保护表

| 对象 | 不可变字段 | 可变字段 | 允许删除 | 当前保护 | 推荐 P0 保护 |
|---|---|---|---|---|---|
| `comparison_results` | `snapshot,input_fingerprint,snapshot_version,comparison_plan_id,created_at` | `stale_at,stale_reason` | 否（仅计划删除级联/演示重置） | 库 §3.9.4 文字“snapshot 禁止 UPDATE”；无机制 | **列级 UPDATE 权限**：仅 `stale_at,stale_reason`；或守卫触发器 |
| `verification_items` | `task_id,item_code,found,excerpt,locator,archive_item_id,archive_value_snapshot,claim_snapshot,snapshot_version,text_match` | `disposition,manual_excerpt,disposition_note,disposed_by,disposed_at` | 否（仅任务级联） | 库 §3.8.2 文字“证据快照不可变”；无机制 | **列级 UPDATE 权限**：仅处置字段；或守卫触发器 |
| `communication_versions` | 全部（`record_id,version_no,content,change_type,created_by,created_at`） | 无 | 否（仅记录级联） | 库 §3.6.2 无机制 | **SELECT/INSERT only**（应用角色） |
| `viewing_observations` | 全部（`viewing_record_id,content,observed_at,created_at`） | 无 | 否（仅记录级联） | 库 §3.5.2 无机制 | **SELECT/INSERT only** |
| `source_assertions` | `item_id,source_type,material_id,communication_version_id,viewing_observation_id,content_text/content_num/content_bool,unit,condition_label,asserted_at,asserted_by,origin_claim_id` | `source_status,excerpt,superseded_by`（删除清空/版本取代） | 否 | 库 §3.4.4 仅 CHECK；无列级权限 | **应用服务列级校验**；可选列级 UPDATE（仅 status/excerpt/superseded_by） |
| `information_history` | 全部 | 无 | 否 | 库 §3.4.5 文字“只 INSERT”；§7.4 方向 | **SELECT/INSERT only 或触发器**（必须） |
| `comparison_summaries` | 全部（`result_id,summary_text,model,prompt_version,created_at`） | 无 | 否（仅结果级联） | 库 §3.9.5 文字“新增不覆盖” | **SELECT/INSERT only** |
| `issue_logs` | 全部（`issue_id,content,actor_user_id,created_at`） | 无 | 否（仅问题级联） | 库 §3.7.3 无机制 | **SELECT/INSERT only**（建议） |
| `audit_logs` | 全部 | 无 | 否 | 库 §7.4 文字“仅 INSERT” | **SELECT/INSERT only** |

附：`verification_tasks.completed_at`、`extracted_claims.disposition`、`information_items.confirm_status/value`、`issues.status` 属**业务状态可变**，正常 UPDATE，不在不可变保护范围。

### 5.2 P0 实现方案

**首选：两个数据库角色**
- `migrator`：DDL/迁移；`app`：运行期 DML。
- `app` 对上述追加表仅 `SELECT,INSERT`；对 `comparison_results` 仅 `UPDATE(stale_at,stale_reason)`；对 `verification_items` 仅 `UPDATE(disposition,manual_excerpt,disposition_note,disposed_by,disposed_at)`；对 `source_assertions` 仅 `UPDATE(source_status,excerpt,superseded_by)`。
- SQLAlchemy 只 UPDATE 变更字段（unit of work），列级权限可工作；禁止全列 UPDATE。
- 优点：无触发器、无 PL/pgSQL；权限即约束；适合 3 人团队和 Docker Compose。

**备选：单角色部署**
- 对 `information_history`、`comparison_results`、`verification_items` 加最小触发器（只保护核心 3 类）；其余靠应用角色/代码。
- 不建议给所有表统一加触发器。

**删除**：P0 不提供用户删除这些对象的入口；`comparison_results`/`verification_items` 等仅随计划/任务/演示重置级联（且级联范围有限）。不要为“不可变”禁止级联删除，否则演示重置无法执行。

---

## 6. 文档修改清单

| 文档 | 章节 | 需要修改的内容 | 原因 | 联动 |
|---|---|---|---|---|
| 阶段二 | §6.5.5 L345–351 | 重试总次数=3（含首次）；退避 30/60；120 仅 max≥4 | 语义/退避一致 | §6.5.4 回收 |
| 阶段二 | §6.5.6 L353–358 | `job_dedupe_key`→`write_key`（job 内）/`enqueue_key`（建任务）；`content_key`→`dedupe_key`；三键定义 | 命名冲突/循环依赖 | 阶段三 §5.0/§6.3、阶段四 |
| 阶段二 | §6.5.1/§6.5.4 | 说明任务表可承载维护任务（`cleanup_material_file`）或注明统一后台任务 | 文件清理 | §6.5.6 |
| 阶段三 | S2 L82–91 | 补“材料删除→墓碑＋清理任务→Worker 删文件” | 删除流程缺失 | 阶段四 §3.4.1 |
| 阶段三 | §5.0 L258–285 | `retry` 改总次数语义；`job_dedupe_key` 命名 | 与阶段二/四一致 | §8.1 |
| 阶段三 | §6.3 L420–433 | `content_key`/`job_dedupe_key` 与阶段二/四统一 | 重提取/幂等 | §5.0 |
| 阶段三 | §8.1 L470 | 退避/次数同步 | 一致 | §5.0 |
| 阶段四 | §3.4.1 L236–264 | 删除事务边界；`materials` 唯一 `storage_key`；清理任务 | 文件删除缺陷 | §5/§7 |
| 阶段四 | §3.10.1 L689–727 | `task_type` 加 `cleanup_material_file`；`job_dedupe_key`→`enqueue_key`；重试 | 任务/键 | §7.1 |
| 阶段四 | §3.4.4 L321–357 | `UNIQUE(id,item_id)`；`dedupe_key` 语义；`UNIQUE(agent_job_id,dedupe_key)` | 追溯/幂等 | §3.4.3 |
| 阶段四 | §3.4.3 L283–319 | 复合 FK `(baseline_assertion_id,id)` | 基线归属 | §3.4.4 |
| 阶段四 | §3.4.6/§3.4.7 L380–413 | `UNIQUE(id,item_id)`；join 加 `item_id`＋双复合 FK | 差异归属 | §3.4.4 |
| 阶段四 | §3.6.3 L481–519 | 入档三校验；`dedupe_key` 语义 | 追溯/键 | §3.4.4 |
| 阶段四 | §3.8.2 L587–616 | 证据字段列级保护；仅处置字段可更新 | 不可变 | §7.4 |
| 阶段四 | §3.9.4/§3.9.5 L654–685 | 快照列级保护；摘要只增 | 不可变 | §7.4 |
| 阶段四 | §7.1 L885–910；§7.4 L935–939 | 清理任务事务；追加/不可变权限/触发器 | 事务/保护 | §3.10.1 |
| 阶段四 | §5 L808–837 | 删除顺序/清理任务 | 生命周期 | §3.4.1 |
| 阶段一 | — | 无需修改 | INV-04/05/13/16/19 不变 | — |

---

## 7. 项目组决策与实现默认值

**无新增项目组业务决策。** 以下为实现默认值，可按偏好调整，不影响业务规则：

1. 重试采用“总执行 3 次（含首次）”还是“3 次重试（总 4 次）”：**推荐总 3 次**（与阶段二“含首次”一致）；后者仅改 `max_attempts=4`、退避 30/60/120。
2. 清理任务复用 `agent_jobs` 还是独立 `maintenance_jobs`：**推荐复用**；独立表仅语义更清晰，成本更高。
3. 不可变保护用角色列级权限还是触发器：**推荐角色权限**；单角色部署时对核心 3 类用触发器。
4. 手动重新提取是否强制 `Idempotency-Key`：**推荐强制**（API 契约）；否则服务端只能生成新 key，双击可能重复建任务。

B′ 材料替换、C6 比较映射不受五项修复影响，保持既有待确认状态。

**结论**：推荐方案可在不改阶段一业务规则的前提下闭合五项问题；阶段二/三仅需同步任务/键/删除流程；阶段四需改表结构（材料唯一、差异 join、复合 FK）与保护机制。
