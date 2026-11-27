# RentMate 数据库设计方案审查摘录

> **历史材料，不作为当前开发依据。** 本文停留在 2026-11-20 修复前版本：其中 `job_dedupe_key`、`extracted_claims` 全局唯一、材料删除"同事务内删除物理文件"等表述，**已被阶段四 2026-11-21 定稿修订取代**。以《RentMate 数据库设计方案_阶段四.md》为准。

**来源**：`RentMate 数据库设计方案_阶段四.md`（2026-11-20）。本文件仅为摘录/压缩，不新增设计、不修改原方案；字段说明省略重复项，保留关键字段、FK、UNIQUE、CHECK、INDEX。行号指原方案。

---

## 1. Material / MaterialLink

### 1.1 `materials`（原方案 §3.4.1，L236–264）

| 字段 | 类型 | 空 | 默认 | 约束/说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| plan_id | uuid | N | — | FK rental_plans，RESTRICT；**计划级归属** |
| title | varchar(200) | N | — | — |
| material_type | varchar(16) | N | — | CHECK：`text/pdf/word/image/other` |
| origin | varchar(24) | N | — | CHECK：`upload/communication/viewing/contract/other` |
| content_text | text | Y | — | 文本材料 |
| parsed_text | text | Y | — | 解析缓存（可清空） |
| storage_key | varchar(500) | Y | — | 文件对象键（可清空） |
| mime_type | varchar(120) | Y | — | — |
| byte_size | bigint | Y | — | CHECK ≥0 |
| checksum_sha256 | char(64) | Y | — | 去重/校验 |
| parse_status | varchar(16) | N | 'pending' | CHECK：`pending/parsed/parse_failed/extraction_failed` |
| parse_error | text | Y | — | — |
| uploaded_by | uuid | N | — | FK users，RESTRICT |
| deleted_at | timestamptz | Y | — | 墓碑时间 |
| content_deleted_at | timestamptz | Y | — | 内容清除时间 |
| created_at / updated_at | timestamptz | N | now() | — |

**CHECK**：
- 未删除时至少一种内容：`deleted_at IS NOT NULL OR content_text IS NOT NULL OR storage_key IS NOT NULL`。
- 删除后内容为空：`deleted_at IS NULL OR (content_text IS NULL AND parsed_text IS NULL AND storage_key IS NULL)`。

**INDEX**：`(plan_id,created_at DESC)`、`(plan_id,parse_status)`、`(checksum_sha256)`。

**删除/墓碑（同一事务）**：
1. 不 DELETE 行；置 `deleted_at`、`content_deleted_at`；
2. 清空 `content_text/parsed_text/storage_key`，删除物理文件；
3. `material_links` 中该材料全部**活跃**引用置 `unlinked_at=now()`；
4. `source_assertions` 中该材料的断言置 `source_status='deleted'`、`excerpt=NULL`；
5. 候选记录、来源元数据、历史保留（D5/D-97）。

### 1.2 `material_links`（§3.4.2，L266–281）

| 字段 | 类型 | 空 | 默认 | 约束/说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| material_id | uuid | N | — | FK materials，RESTRICT |
| target_type | varchar(24) | N | — | CHECK：`property/communication/viewing_record/viewing_observation/verification_task/issue` |
| target_id | uuid | N | — | 多态目标 |
| linked_by | uuid | N | — | FK users |
| linked_at | timestamptz | N | now() | — |
| unlinked_at | timestamptz | Y | — | 非空=已解除 |
| note | text | Y | — | — |

**UNIQUE/INDEX**：
- 部分唯一 `UNIQUE(material_id,target_type,target_id) WHERE unlinked_at IS NULL`（同一材料同一目标仅一个活跃引用）。
- `INDEX(target_type,target_id,unlinked_at)`、`(material_id,unlinked_at)`。

**生命周期/多态约束**：
- 解除引用＝置 `unlinked_at`，不删除材料、不影响其他引用、不改断言/确认状态。
- 无 DB 级目标 FK；应用层校验目标存在且属同一计划；目标删除/记录删除时由应用置 `unlinked_at`；定期巡检孤儿 link。
- 备选（每目标一张 link 表）多 5 张表，P0 采用多态方案（§2.2，L85）。

---

## 2. InformationItem / SourceAssertion / DifferenceRecord / ExtractedClaim / History

### 2.1 `information_items`（§3.4.3，L283–319）

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| property_id | uuid | N | — | FK properties，RESTRICT |
| item_code | varchar(64) | Y | — | 目录代码；自定义为空 |
| name / category / nature | varchar(120)/(32)/(32) | N | — | 类别/性质由应用校验（7 类/5 性质） |
| unit | varchar(16) | Y | — | — |
| condition_label | varchar(200) | Y | — | 适用条件（多条件） |
| group_id | uuid | Y | — | 事项组标识（属性，非对象） |
| value_text / value_num / value_bool | text / numeric(14,4) / boolean | Y | — | 当前展示值 |
| baseline_value_text / _num / _bool | text / numeric(14,4) / boolean | Y | — | 最后确认基线 |
| baseline_assertion_id | uuid | Y | — | FK source_assertions，**DEFERRABLE** |
| confirm_status | varchar(16) | N | 'pending' | `pending/confirmed/recheck/excluded` |
| status_before_exclusion | varchar(16) | Y | — | `pending/confirmed` |
| confirmed_at / excluded_at | timestamptz | Y | — | — |
| version | int | N | 1 | 乐观锁 |
| created_at / updated_at | timestamptz | N | now() | — |

**CHECK**：
- `pending` ⇒ `baseline_assertion_id IS NULL`；
- `confirmed/recheck` ⇒ `baseline_assertion_id IS NOT NULL`；
- `excluded` ⇒ `status_before_exclusion IS NOT NULL`；
- `group_id` 非空 ⇒ `condition_label` 非空；
- `num_nonnulls(value_text,value_num,value_bool) <= 1`；基线同理。

**INDEX**：`(property_id,confirm_status)`、`(property_id,category)`、`(property_id,group_id)`、`(property_id,item_code)`。

**差异状态**：不落列；由 `difference_records` 未决记录派生。`excluded` 时差异“休眠”＝查询过滤未决记录，**不修改差异状态**；恢复后同一未决记录重新可见（阶段一 INV-12/D2；本方案 L319 明确“不落列”）。

### 2.2 `source_assertions`（§3.4.4，L321–357）

| 字段 | 类型 | 空 | 说明 |
|---|---|---|---|
| id | uuid | N | PK |
| item_id | uuid | N | FK information_items，RESTRICT |
| source_type | varchar(24) | N | `material/communication/viewing_observation/manual` |
| material_id | uuid | Y | FK materials，RESTRICT |
| communication_version_id | uuid | Y | FK communication_versions，RESTRICT |
| viewing_observation_id | uuid | Y | FK viewing_observations，RESTRICT |
| excerpt | text | Y | 原文摘录；删除时清空 |
| locator | jsonb | Y | 页/段/字符区间 |
| content_text / _num / _bool | text / numeric(14,4) / boolean | Y | 结构化值 |
| unit / condition_label | varchar(16)/(200) | Y | — |
| source_status | varchar(16) | N | `available/deleted`，默认 available |
| asserted_at | timestamptz | N | 提取/录入时点 |
| asserted_by | uuid | N | FK users（录入者；来源身份由 source_type/载体表达） |
| agent_job_id | uuid | Y | FK agent_jobs，SET NULL |
| origin_claim_id | uuid | Y | FK extracted_claims，**DEFERRABLE** |
| revision_of / superseded_by | uuid | Y | 自 FK（同源旧断言/被取代） |
| dedupe_key | varchar(200) | Y | 候选幂等键 |
| created_at | timestamptz | N | — |

**CHECK/UNIQUE/INDEX**：
- 来源载体四选一：material→material_id 非空、其余空；communication→version_id 非空、其余空；viewing_observation→observation_id 非空、其余空；manual→三者皆空。
- `source_type='manual' OR source_status='deleted' OR excerpt IS NOT NULL`。
- `num_nonnulls(content_text,content_num,content_bool) <= 1`。
- `revision_of/superseded_by` 不得等于自身 id。
- `UNIQUE(dedupe_key)`；**`UNIQUE(origin_claim_id) WHERE origin_claim_id IS NOT NULL`**（一条入档条目只生成一条断言）。
- `INDEX(item_id,source_status)`、`(material_id)`、`(communication_version_id)`、`(viewing_observation_id)`、`(agent_job_id)`、`(superseded_by)`。
- 沟通断言必须指向 `communication_version_id`，不得指向可变记录；材料删除→`source_status='deleted'`、摘录清空；manual 恒可用（INV-20）。

### 2.3 `difference_records`（§3.4.6，L380–400）

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| item_id | uuid | N | — | FK information_items，RESTRICT |
| status | varchar(16) | N | 'open' | `open/resolved` |
| opened_at | timestamptz | N | now() | — |
| resolved_at | timestamptz | Y | — | — |
| resolved_by | uuid | Y | — | FK users，SET NULL |
| resolution_type | varchar(24) | Y | — | `keep_baseline/adopt_new/split_conditions` |
| resolution_note | text | Y | — | 用户解释 |
| originating_job_id | uuid | Y | — | FK agent_jobs，SET NULL |
| created_at | timestamptz | N | — | — |

**关键约束**：
- 状态/解决一致性 CHECK：`open` ⇒ `resolved_at/resolution_type` 皆空；`resolved` ⇒ 二者皆非空。
- **部分唯一 `UNIQUE(item_id) WHERE status='open'`**：DB 层保证每信息项最多一个未决差异；并发插入冲突→捕获后并入现有记录（S4-A）。
- `INDEX(item_id,status)`。
- **暂存疑**：DB 不设 `uncertain` 状态；暂存疑＝保持 `status='open'`（阶段三 S4-B）；只有维持/采用/多条件才置 `resolved`＋`resolution_type`。
- **休眠/激活**：不落列、不改 status；`excluded` 时查询过滤（休眠），恢复后同一 open 记录重新可见（阶段一 INV-12/D2）。

### 2.4 `difference_record_assertions`（§3.4.7，L402–413）

| 字段 | 类型 | 空 | 说明 |
|---|---|---|---|
| id | bigserial | N | PK |
| difference_id | uuid | N | FK difference_records，CASCADE |
| assertion_id | uuid | N | FK source_assertions，RESTRICT |
| role | varchar(16) | N | `baseline/challenger/additional` |
| added_at | timestamptz | N | — |

`UNIQUE(difference_id,assertion_id)`；`INDEX(assertion_id)`。**支持 S4-A 多新来源并入同一未决差异**，各自保留断言与来源。

### 2.5 `extracted_claims`（§3.6.3，L481–519）

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| property_id | uuid | N | — | FK properties，RESTRICT |
| source_type | varchar(24) | N | — | `communication/viewing_observation` |
| communication_version_id | uuid | Y | — | FK communication_versions，RESTRICT |
| viewing_observation_id | uuid | Y | — | FK viewing_observations，RESTRICT |
| claim_type | varchar(16) | N | — | `condition/commitment/open_question` |
| content | text | N | — | 提取内容 |
| original_content | text | Y | — | 用户修改前内容 |
| excerpt | text | N | — | 原文摘录 |
| locator | jsonb | Y | — | — |
| confidence | numeric(4,3) | Y | — | 0–1，仅参考 |
| uncertainty_note | text | Y | — | — |
| disposition | varchar(16) | N | 'pending' | `pending/archived/issue_created/issue_linked/kept/ignored` |
| resulting_item_id / _assertion_id / _issue_id | uuid | Y | — | FK，DEFERRABLE |
| disposed_by / disposed_at | uuid / timestamptz | Y | — | — |
| agent_job_id | uuid | Y | — | FK agent_jobs，SET NULL |
| content_hash | char(64) | N | — | 去重 |
| dedupe_key | varchar(200) | Y | — | 任务级幂等 |
| created_at / updated_at | timestamptz | N | now() | — |

**CHECK/UNIQUE**：
- 来源 CHECK：communication→version 非空、observation 空；viewing→observation 非空、version 空。
- 处置引用 CHECK：`archived`⇒item＋assertion 非空、issue 空；`issue_created/issue_linked`⇒issue 非空、item/assertion 空；`pending/kept/ignored`⇒三者皆空。
- `pending` 之外⇒`disposed_by/disposed_at` 非空。
- 部分唯一 `(communication_version_id,content_hash)`、`(viewing_observation_id,content_hash)`；`UNIQUE(dedupe_key)`。
- **不建 `contract_eligible` 列**：D-100 资格由 `disposition`＋`claim_type` 应用层派生（入档=档案身份；仅保留且 commitment=单方陈述；问题/忽略/待处置/已排除不参与）。

### 2.6 `information_history`（§3.4.5，L359–378）

字段：id bigserial PK；item_id FK RESTRICT；event_type CHECK（created/confirmed/modified/recheck_entered/recheck_resolved/excluded/restored/difference_opened/difference_resolved/condition_split/source_deleted/source_revised）；actor_user_id FK SET NULL；actor_type `user/system/agent`；before/after_value JSONB；before/after_status；related_assertion_id / related_difference_id（SET NULL）；reason；created_at。**只 INSERT**；`INDEX(item_id,created_at DESC)`。

### 2.7 关系说明（摘自 §4.4，L777–804）

```
information_items 1─* source_assertions
information_items 1─* difference_records
difference_records 1─* difference_record_assertions
source_assertions 1─* difference_record_assertions
extracted_claims 0..1─1 information_items（入档）
extracted_claims 0..1─1 source_assertions（入档断言）
information_items 1─* information_history
```

追溯链：信息项 → 断言 → 来源载体/版本；入档条目 → `origin_claim_id` → 断言 → 信息项。受控冗余说明见 §4.3（L766–775）。

---

## 3. `agent_jobs`（§3.10.1，L689–727；§7.1，L885–910）

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| user_id | uuid | N | — | FK users，RESTRICT |
| plan_id | uuid | Y | — | FK rental_plans，SET NULL |
| task_type | varchar(32) | N | — | `extract_material/extract_commitments/organize_observation/extract_contract_items/summarize_comparison/suggest_issues` |
| target_type | varchar(24) | N | — | `material/communication_version/viewing_record/verification_task/comparison_result/property` |
| target_id | uuid | N | — | 多态目标 |
| status | varchar(16) | N | 'queued' | `queued/running/succeeded/failed/needs_manual/cancelled` |
| attempt | int | N | 0 | ≥0 |
| max_attempts | int | N | 3 | ≥1 |
| next_attempt_at | timestamptz | Y | — | 退避重试 |
| lease_expires_at | timestamptz | Y | — | 租约 |
| worker_id | varchar(64) | Y | — | 领取者 |
| last_error / error_code | text / varchar(32) | Y | — | 错误分类 |
| payload | jsonb | N | — | 只读上下文引用/参数 |
| result_json | jsonb | Y | — | 任务产物（非业务事实源） |
| job_dedupe_key | varchar(200) | N | — | 唯一，防重复建任务 |
| prompt_version / model | varchar(32)/(80) | Y | — | — |
| tokens_in / tokens_out / latency_ms | int | Y | — | — |
| started_at / finished_at | timestamptz | Y | — | — |
| created_at | timestamptz | N | now() | — |

**CHECK**：
- task_type/target_type/status 枚举；**任务/目标匹配**（extract_material→material；extract_commitments→communication_version；organize_observation→viewing_record；extract_contract_items→verification_task；summarize_comparison→comparison_result；suggest_issues→property）。
- `attempt >= 0 AND max_attempts >= 1 AND attempt <= max_attempts`。
- `status='running'` ⇒ `worker_id`/`lease_expires_at` 非空。
- `succeeded/failed/cancelled` ⇒ `finished_at` 非空。
- `UNIQUE(job_dedupe_key)`。

**INDEX**：部分 `(status,next_attempt_at) WHERE status='queued'`；部分 `(status,lease_expires_at) WHERE status='running'`；`(user_id,created_at DESC)`、`(target_type,target_id)`。`target_id` 多态，无 DB 目标 FK，应用校验＋巡检。

**领取 SQL（原文 §7.1）**：
```text
BEGIN;
UPDATE agent_jobs
SET status='running', worker_id=:w,
    lease_expires_at=now()+interval '5 minutes',
    attempt=attempt+1, started_at=now()
WHERE id=(
  SELECT id FROM agent_jobs
  WHERE (status='queued' AND (next_attempt_at IS NULL OR next_attempt_at<=now()))
     OR (status='running' AND lease_expires_at<now() AND attempt < max_attempts)
  ORDER BY created_at
  FOR UPDATE SKIP LOCKED LIMIT 1
)
RETURNING *;
COMMIT;
```

**租约/回收**：租约 5 分钟；超 2 分钟每 60 秒续租（`WHERE id=? AND worker_id=?`）；每轮先 `reap_expired()` 将 `running+expired+attempt>=max_attempts` 置 `failed`，领取 SQL 只选 `attempt<max_attempts`。

**重试**：可重试错误置回 `queued`＋`next_attempt_at`（30/60/120s）；不可重试→`failed`/`needs_manual`；置回 queued 或终态时清空 `worker_id/lease_expires_at`。

**幂等/结果**：
- 任务级：`job_dedupe_key` 唯一；
- 业务级：`source_assertions.dedupe_key` / `extracted_claims.dedupe_key` 唯一；`content_hash` 防同源重复；
- 结果一致性：候选/断言/条目写入＋`status='succeeded'`＋`finished_at` **同一事务**；LLM 调用在事务外；
- 旧 Worker 双写防护：写前校验 `worker_id`/`lease_expires_at`。

---

## 4. ComparisonResult / ComparisonSummary / VerificationTask / VerificationItem

### 4.1 `verification_tasks`（§3.8.1，L573–585）

| 字段 | 类型 | 空 | 说明 |
|---|---|---|---|
| id | uuid | N | PK |
| property_id | uuid | N | FK properties，RESTRICT |
| contract_material_id | uuid | N | FK materials，RESTRICT |
| created_by | uuid | N | FK users |
| completed_at | timestamptz | Y | 十项均处置后置位 |
| created_at | timestamptz | N | — |

无独立状态枚举；任务态由 `completed_at`＋AgentJob 派生。`INDEX(property_id,created_at DESC)`。

### 4.2 `verification_items`（§3.8.2，L587–616）

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| task_id | uuid | N | — | FK verification_tasks，CASCADE |
| item_code | varchar(32) | N | — | 固定十项代码 |
| found | boolean | N | — | 是否检索到 |
| excerpt / locator | text / jsonb | Y | — | 合同摘录/定位 |
| archive_item_id | uuid | Y | — | FK information_items，SET NULL |
| archive_value_snapshot | jsonb | Y | — | 生成时档案值/状态 |
| claim_snapshot | jsonb | N | '[]' | 参与对照的沟通条目（id/身份/excerpt） |
| snapshot_version | smallint | N | 1 | 证据快照版本 |
| text_match | varchar(16) | Y | — | `match/mismatch/undetermined` |
| disposition | varchar(16) | N | 'pending' | `pending/accepted/modified/ignored` |
| manual_excerpt / disposition_note | text | Y | — | — |
| disposed_by / disposed_at | uuid / timestamptz | Y | — | — |
| created_at / updated_at | timestamptz | N | now() | — |

**CHECK/UNIQUE**：
- `item_code IN (十项)`；`text_match`/`disposition` 枚举。
- `found=false OR excerpt IS NOT NULL`（N3 允许无摘录）。
- `disposition='pending'` 之外⇒`disposed_by/disposed_at` 非空。
- `UNIQUE(task_id,item_code)`（每任务恰十行）；`INDEX(archive_item_id)`。
- 证据快照不可变；`snapshot_version`。

### 4.3 `comparison_results`（§3.9.4，L654–670）

| 字段 | 类型 | 空 | 默认 | 说明 |
|---|---|---|---|---|
| id | uuid | N | gen_random_uuid() | PK |
| comparison_plan_id | uuid | N | — | FK comparison_plans，CASCADE |
| created_by | uuid | N | — | FK users |
| input_fingerprint | char(64) | N | — | 输入指纹（需求/档案/问题版本） |
| snapshot | jsonb | N | — | 维度/需求/单元格/状态徽标/未处理问题 |
| snapshot_version | smallint | N | 1 | 快照结构版本 |
| stale_at / stale_reason | timestamptz / text | Y | — | 可能过期标记 |
| created_at | timestamptz | N | now() | — |

**约束/不可变**：`CHECK jsonb_typeof(snapshot)='object'`；`INDEX(comparison_plan_id,created_at DESC)`。`snapshot/created_at/input_fingerprint` 禁止 UPDATE；仅 `stale_at/stale_reason` 可更新（触发器/权限）。重跑新增结果，不覆盖。

### 4.4 `comparison_summaries`（§3.9.5，L672–685）

| 字段 | 类型 | 空 | 说明 |
|---|---|---|---|
| id | uuid | N | PK |
| result_id | uuid | N | FK comparison_results，CASCADE |
| agent_job_id | uuid | Y | FK agent_jobs，SET NULL |
| summary_text | text | N | — |
| model / prompt_version | varchar(80)/(32) | Y | — |
| created_at | timestamptz | N | — |

`INDEX(result_id,created_at DESC)`；展示取最新一条；重新生成**新增记录**，不覆盖；历史摘要保留。摘要独立于不可变快照。

### 4.5 关联约束

- `verification_tasks 1─* verification_items`；`UNIQUE(task_id,item_code)` 保证恰十行。
- `verification_items.archive_item_id` 指向生成时的档案信息项；`SET NULL` 不删除逐项结果；值/状态存 `archive_value_snapshot`。
- `comparison_plans 1─* comparison_results 1─* comparison_summaries`；结果快照不可变，摘要只增不改。
- `verification_tasks.contract_material_id`、`comparison_results.comparison_plan_id` 的删除策略见 §5（原方案 L808–837）。

---

## 5. 领域对象—数据库表映射与不建表理由

### 5.1 完整映射（摘自 §2.1，L50–79）

| 领域对象 | 数据库承载 | 映射方式 |
|---|---|---|
| User | `users` | 1:1 |
| RentalPlan | `rental_plans` | 1:1 |
| Requirement | `requirements` | 1:1；`status='deleted'` 软删除 |
| Property | `properties` | 1:1 |
| Material | `materials` | 1:1；墓碑删除，行保留 |
| MaterialLink | `material_links` | 1:N 关联实体；多态目标 |
| InformationItem | `information_items` | 1:1；多条件兄弟行＋`group_id`/`condition_label` |
| SourceAssertion | `source_assertions` | 1:N；三可空 FK＋类型 CHECK |
| InformationHistory | `information_history` | 追加表，只 INSERT |
| DifferenceRecord | `difference_records`＋`difference_record_assertions` | 主表＋断言关联（多来源并入） |
| ExtractedClaim | `extracted_claims` | 1:1；处置五态；入档回指 |
| ViewingChecklist | **合并** `viewing_records.checklist` JSONB | 1:1、无独立生命周期 |
| ViewingRecord | `viewing_records` | 1:1 |
| ViewingObservation | `viewing_observations` | 1:N；不可变 |
| CommunicationRecord | `communication_records` | 1:1；`current_version_no` |
| CommunicationVersion | `communication_versions` | 1:N；不可变 |
| VerificationTask | `verification_tasks` | 1:1 |
| VerificationItem | `verification_items` | 1:10；证据快照 |
| Issue | `issues`＋`issue_links` | 主表＋多态依据 |
| IssueLog | `issue_logs` | 追加表 |
| ComparisonPlan | `comparison_plans`＋`comparison_plan_properties` | 主表＋参与房源 |
| ComparisonDimension | `comparison_dimensions` | 1:N；方案级配置 |
| ComparisonResult | `comparison_results` | 1:N；不可变快照＋`stale_at` |
| ComparisonSummary | `comparison_summaries` | 1:N 独立附属记录 |
| AgentJob | `agent_jobs` | 技术表；六状态＋租约/重试/幂等 |
| UserSession / AuditLog | `user_sessions` / `audit_logs` | 技术支撑表 |

合计 29 张表（另加 `alembic_version`）。

### 5.2 不独立建表的理由（§2.3，L92–99）

- **ItemCatalog**：不建表。信息项代码/十项代码为应用常量；避免 P0 引入全局字典实体与维护界面。DB 无法对开放目录做 CHECK，由应用校验；十项用 CHECK 固化。
- **RequirementHistory**：不建表。需求快照存于 `comparison_results.snapshot.requirements`；需求表保留 `updated_at`/`deleted_at`。独立历史属后续（阶段一 §11 C4）。
- **MaterialVersion**：不建表。B′ 未确认；P0 不支持材料替换。若后续采纳，新增 `material_versions`＋`source_assertions.material_version_id`，不改现有表语义。
- 附：**ItemCondition** 不建表（兄弟信息项＋`group_id`/`condition_label`）；**ViewingChecklist** 合并进 `viewing_records.checklist`。

---

## 6. B′ 材料替换 / C6 比较映射的处理与影响

### 6.1 B′ 材料替换（§2.2 L90；§2.3 L97；§9.2 L994；§9.3 L1004）

- **当前方案**：P0 不建 `material_versions`，`source_assertions` 无 `material_version_id`；`materials` 仅墓碑删除，不支持同材料替换。
- **已保留的领域规则**：D-99/I7b/G2-11 的“材料修改/替换”规则仍在业务文档中；P0 不实现入口。
- **若 B′ 采纳**：新增 `material_versions` 表，并在 `source_assertions` 增加 `material_version_id`（可空 FK）；旧断言指向旧版本，替换后断言指向新版本。**具体字段未在现有方案定义**，待 B′ 确认后设计。
- **影响**：+1 表、+1 FK、迁移、替换工作流与旧/新文件保留策略；不影响现有 `materials`/`material_links`/墓碑删除语义。
- **尚待确认**：P0/P1 归属；旧版本文件保留程度；替换与重新上传的业务区分。

### 6.2 C6 比较映射（§2.2 L87；§3.9.4 L654–670；§9.2 L995）

- **当前方案**：`comparison_results.snapshot` 存**原始值、状态徽标、缺失/差异/未处理问题**；不建五种比较状态列，不做服务端硬编码；`snapshot_version` 支持结构演进。
- **映射位置**：应用层读取快照时按 C6 结论生成展示状态（信息状态/匹配状态/来源徽标），不写回 DB。
- **若 C6 确定**：无需改表；仅调整应用层映射函数；若快照结构变化，提升 `snapshot_version` 并做读取兼容。
- **影响**：不影响 29 张表结构；不影响验收；仅影响比较页面展示与摘要输入。
- **尚待确认**：C6 的具体状态名称与映射规则（既有待确认事项，不在本方案中选边）。

### 6.3 其他未明确项（如实标注）

- `difference_records` **无 `uncertain` 状态**：暂存疑由 `status='open'` 表达（阶段三 S4-B），DB 未新增字段。
- 休眠/激活 **无独立列**：由 `excluded`＋未决差异查询派生（阶段一 INV-12/D2）。
- `ComparisonSummary` **无 `is_current` 列**：展示按 `created_at DESC` 取最新，历史保留。
- `VerificationTask` **无状态枚举**：由 `completed_at`＋AgentJob 派生。
- `agent_jobs.target_id` **无 DB 目标 FK**：多态，应用校验＋巡检。
