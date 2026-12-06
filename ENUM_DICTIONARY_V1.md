# RentMate 枚举字典 v1（ENUM_DICTIONARY_V1）

> 适用：API Contract v1（P0 已冻结）、前端页面文案、Mock Fixtures、测试用例。
> 依据：需求 V1.2 §3.3/§4.5.4/§4.10、阶段四 §3/§4、阶段五 §4、决策 D-103～D-105、A2。
> 规则：**API 与数据库统一使用“下划线小写码值”**；前端展示使用本表 `中文文案`；**码值不得本地化**。

## 1. 会话与账户

| 枚举 | 码值 | 中文文案 | 说明 |
|---|---|---|---|
| `role` | `user` | 普通用户 | D-105 |
| | `admin` | 管理员 | 工程/运维角色，非业务角色（D-103） |

## 2. 计划与需求

| 枚举 | 码值 | 中文文案 | 说明 |
|---|---|---|---|
| `requirement.status` | `active` | 生效中 | 参与新比较与新看房清单 |
| | `shelved` | 已暂搁 | 保留记录，不参与新比较/新清单（需求 §4.2） |
| | `deleted` | 已删除 | 软删除，历史快照仍可引用 |
| `requirement.kind` | `hard` | 硬性条件 | 不被偏好抵消 |
| | `preference` | 偏好 | 展示实际值，不做权重（D-03） |
| `requirement.importance` | `1` / `2` / `3` | 低 / 中 / 高 | 可空；仅排序展示，不做权重 |

## 3. 房源

| 枚举 | 码值 | 中文文案 | 说明 |
|---|---|---|---|
| `property.status` | `to_learn` | 待了解 | 默认值；仅用户可改 |
| | `considering` | 考虑中 | |
| | `abandoned` | 已放弃 | 默认不进入新比较，可手动纳入 |
| | `signed` | 已签约 | 同上 |

## 4. 材料

| 枚举 | 码值 | 中文文案 | 说明 |
|---|---|---|---|
| `material.parse_status` | `pending` | 待处理 | 技术状态，与确认状态三层分离（D-3） |
| | `parsed` | 已解析 | 有可解析文本；可进入提取 |
| | `parse_failed` | 解析失败 | 原件保留，可手动录入 |
| | `extraction_failed` | 提取失败 | 阶段四 §3.4.1 的存储码；保留已成功的 `parsed_text`，允许手动重新提取，成功后恢复 `parsed` |
| | `stored` | 已保存（无需解析） | 图片等仅保存材料：不产生 AgentJob、不进入提取、不要求 `parsed_text`；不是 `pending`，也不是 `parsed` |
| `material.origin` | `upload` | 用户上传 | |
| | `communication` | 沟通附件 | |
| | `viewing` | 看房附件 | |
| | `contract` | 合同 | 用于核对任务 |
| | `other` | 其他 | |
| `material_link.target_type` | `property` | 房源 | 阶段四 §3.4.2，仅此六值 |
| | `communication` | 沟通记录 | |
| | `viewing_record` | 看房记录 | |
| | `viewing_observation` | 看房观察 | 看房图片指向观察，不指向整次看房 |
| | `verification_task` | 核对任务 | 仅由 M08 trusted link 内部创建/管理；公开 MAT-09/10 不接受该目标 |
| | `issue` | 问题 | |

## 5. 信息项（三维状态，**不得合并为单枚举**）

| 枚举 | 码值 | 中文文案 | 说明 |
|---|---|---|---|
| `item.confirm_status` | `pending` | 待确认 | 无确认基线 |
| | `confirmed` | 已确认 | 可按规则作为有效档案 |
| | `recheck` | 待复核 | 保留基线；**用户处置前不得自动解除**（D-104） |
| | `excluded` | 已排除 | 可恢复；未决差异休眠 |
| `item.source_status`（聚合） | `available` | 来源可用 | 该信息项全部断言可用 |
| | `partial_deleted` | 部分来源已删除 | 仍有可用断言 |
| | `unavailable` | 来源不可查证 | 全部失效；**不显示为信息错误**（D-96） |
| `item.value_type` | `text` | 文本 | |
| | `number` | 数值 | 数值冲突优先程序比较 |
| | `boolean` | 是否 | |
| | `enum` | 枚举 | |
| `item.category` | 自由字符串 | — | 建议七类见产品文档，用户可调整；**不是** `item_code` |
| `item.nature` | 非空字符串 | — | 阶段四非空。建议值：客观属性、费用信息、条件约定、用户观察、用户评价。不设闭集 |
| `item.has_open_difference` | `true` / `false` | 存在待处理差异 / 无未决差异 | 由未决记录派生，非存储状态 |
| `assertion.source_type` | `material` | 材料 | 载体为材料 id |
| | `communication` | 沟通 | 载体为沟通**版本** id，来源类型不是 `communication_version` |
| | `viewing_observation` | 看房观察 | |
| | `manual` | 手工 | 无载体 |
| `history.actor` | `user` / `system` / `agent` | 用户 / 系统 / 代理 | 阶段四 `actor_type`。历史主键为整数，不是 UUID |

### 5.1 信息项代码（开放目录，`item_code`）

初始示例（不是闭集）：`rent_amount` 租金 ｜ `deposit_amount` 押金 ｜ `payment_cycle` 付款周期 ｜ `other_fees` 其他费用 ｜ `lease_term` 租期 ｜ `handover_condition` 交付条件 ｜ `repair_liability` 维修责任 ｜ `usage_restriction` 使用限制 ｜ `early_termination` 退租条件 ｜ `deposit_refund` 押金退还 ｜ `layout` 户型 ｜ `area` 面积

> **Alpha 正式目录 v1（M10-0）：** `rent_monthly`（月租金）、`payment_terms`（付款方式）、`deposit_amount`（押金）。默认比较维度为 `rent_monthly`、`deposit_amount`；`payment_terms` 为可选维度，不默认加入。上述其余 code 仍为候选/自定义，不因本表出现而自动升格为正式目录。正式目录以 `app/domain/constants.py` 为准。示例中的 `rent_amount` 是早期写法，租金的正式 code 为 `rent_monthly`。

> 未知代码原样读写和展示，不拒收，不编造中文标签。前端按 `category` 分组。未知代码不得写入核对十项，也不得按名称自动配对到十项代码。

## 6. 差异

| 枚举 | 码值 | 中文文案 | 说明 |
|---|---|---|---|
| `difference.status` | `open` | 待处理 | 同一信息项至多一条 open |
| | `resolved` | 已处理 | 进入历史 |
| `difference.outcome`（动作，不落库） | `keep` | 维持原值 | 写入 `keep_baseline`，状态变为已处理 |
| | `adopt` | 采用新值 | 写入 `adopt_new`，状态变为已处理 |
| | `split` | 拆成多条件 | 写入 `split_conditions`，状态变为已处理 |
| | `uncertain` | 暂存疑 | **不写入** `resolution_type`；状态保持 `open` |
| `difference.resolution_type`（存储） | `keep_baseline` | 维持原值 | 仅 `resolved` |
| | `adopt_new` | 采用新值 | 仅 `resolved` |
| | `split_conditions` | 拆成多条件 | 仅 `resolved` |
| | `null` | — | `open` 时必须为空，含存疑 |
| `difference_assertion.role` | `baseline` | 原确认值来源 | |
| | `challenger` | 新来源 | |
| | `additional` | 补充来源 | |

## 7. 待复核处置（F-23，D-104）

| 枚举 | 码值 | 中文文案 | 副作用 |
|---|---|---|---|
| `recheck.outcome` | `keep` | 保留原值 | 回 `confirmed`；基线不变；写 `recheck_resolved` |
| | `adopt` | 采纳新值 | 回 `confirmed`；更新基线；旧断言 superseded |
| | `split` | 拆分信息 | 用户须先确认原项与兄弟项内容；提交后**两条均为 `confirmed`**，待复核结束 |
| | `uncertain` | 标记不确定 | **保持 `recheck`** 并开差异 |

## 8. 看房

| 枚举 | 码值 | 中文文案 | 说明 |
|---|---|---|---|
| `checklist_item.checked` | `true` / `false` | 已勾选 / 未勾选 | |
| `checklist_item.source_type` | `requirement` | 需求 | 清单生成来源（需求 §4.6）。有效需求，含硬性条件与偏好 |
| | `confirmed_item` | 已确认档案信息 | 房源档案中的已确认信息 |
| | `pending_item` | 待确认事项 | 与 `difference_item` 同属第三类 |
| | `difference_item` | 存在差异项 | 与 `pending_item` 同属第三类 |
| `claim.disposition`（看房/沟通共用） | `pending` | 待处置 | |
| | `archived` | 已入档 | 创建/关联信息项＋断言 |
| | `issue_created` | 已建问题 | |
| | `issue_linked` | 已关联问题 | 仅沟通条目可用。看房条目执行该动作返回 422 |
| | `kept` | 仅保留 | 承诺类型可参与核对（D-100） |
| | `ignored` | 已忽略 | |
| `claim.claim_type` | `condition` | 条件 | |
| | `commitment` | 承诺 | 仅此类可“单方陈述”身份参与核对 |
| | `open_question` | 待确认事项 | |
| `claim.source_kind` | `communication` | 沟通 | `source_id` 为沟通版本 id |
| | `viewing_observation` | 看房观察 | `source_id` 为观察 id |
| `communication.channel` | `wechat` | 微信 | |
| | `phone` | 电话 | |
| | `offline` | 线下 | |
| | `other` | 其他 | |

## 9. 问题

| 枚举 | 码值 | 中文文案 | 说明 |
|---|---|---|---|
| `issue.status` | `tracking` | 跟踪中 | 两种终态都从此进入 |
| | `resolved` | 已解决 | 可重新打开为跟踪中。不得直接改为已关闭但未解决 |
| | `closed_unresolved` | 已关闭但未解决 | 只能从跟踪中进入。**关闭 ≠ 解决**（D-49） |
| `issue_link.target_type` | `information_item` / `material` / `viewing_record` / `extracted_claim` / `verification_item` | 信息项 / 材料 / 看房记录 / 提取条目 / 核对项 | 依据对象。存储码是 `extracted_claim`，不是 `claim` |

## 10. 合同核对

| 枚举 | 码值 | 中文文案 | 说明 |
|---|---|---|---|
| `verification_task.status` | `processing` / `completed` / `closed` | 处理中 / 已完成 / 已关闭 | `completed` 只由十项全部非 pending 触发；`closed` 只由用户主动重核产生，不是 Job 失败态 |
| `verification_task.closed_reason` | `user_recheck` | 用户主动重核 | 本期唯一允许值；Job 失败/取消原因由 M11 Job 状态展示 |
| `verification_item.item_code` | `rent` / `deposit` / `payment_cycle` / `other_fees` / `lease_term` / `handover` / `repair` / `usage_limit` / `early_exit` / `deposit_refund` | 租金／押金／支付周期／其他费用／租期／交付条件／维修责任／使用限制／退租条件／押金退还 | **固定十项，不得追加** |
| `verification_item.found` | `true` / `false` | 已检索到 / 未检索到相关条款 | `false` 为合法结果（N3） |
| `verification_item.archive_link_status` | `linked` / `unlinked` | 已关联档案 / 未关联档案 | M08 独立关联状态，不等同于档案 `confirm_status`；`unlinked` 时 `text_match=null` |
| `verification_item.text_match` | `match` | 字面一致 | 不得表述为事实一致/合同有效 |
| | `mismatch` | 字面不一致 | |
| | `undetermined` | 无法对照 | 仅 `found=true`、linked 且档案待确认或已排除。提示「档案信息待确认，无法对照」 |
| | `null` | — | `found=false` 优先（即使 linked+pending/excluded），或 `archive_link_status=unlinked` 时必须为空。`found=false` 提示「未检索到相关条款」；unlinked 提示「未关联档案信息」 |
| `verification.action`（动作，不落库） | `accept` | 接受 | 存储 `accepted` |
| | `modify` | 修改 | 存储 `modified` |
| | `ignore` | 忽略 | 存储 `ignored` |
| | `manual` | 手填摘录 | 写入 `manual_excerpt`，存储状态为 `modified`。不新增存储码 |
| `verification_item.disposition` | `pending` | 待处置 | |
| | `accepted` | 已接受 | |
| | `modified` | 已修改 | 含手填摘录 |
| | `ignored` | 已忽略 | |
| `verification_item.evidence_role` | `archive` | 档案有效信息 | D-100 第一类；仅 linked+confirmed/recheck 出现，`excerpt` 本期为 null |
| | `communication_claim` | 沟通记录中的单方陈述 | D-100 第二类，**必须标注**；仅精确十项 code 的 Claim 进入 item evidence |

> `excluded` 不是 M08 的 item evidence 值。D-100 中以 `communication_claim` 身份参与、但无精确十项 code 的 Claim 存放在任务级 `unlinked_claims`，不复制到十项，也不参与 `text_match`；`archive` 身份由档案项承载。

## 11. 比较

| 枚举 | 码值 | 中文文案 | 说明 |
|---|---|---|---|
| `comparison.info_status` | `confirmed` | 已确认 | 已确认且无未决差异。五值保留。Alpha 不主动返回 `not_applicable` |
| | `pending` | 待确认 | 待确认；或 M04 待复核且无未决差异（`value_display` 为「待复核（参考值：…）」，P-3） |
| | `no_info` | 暂无信息 | 该房源在该条件下没有非 excluded 信息项；或同条件多候选无法确定唯一值（P-2）；或自定义维度未填 `item_code` |
| | `difference` | 存在差异 | 已确认或待复核，且存在未决差异 |
| | `not_applicable` | 不适用 | 五值保留。本期不主动产出，不阻塞冻结 |
| `comparison.match_status` | `match` | 符合 | 仅对 `confirmed` 的 cell、按该维度对应的硬性需求计算（契约 §4.9.5） |
| | `mismatch` | 不符合 | 任一对应的硬性需求不符 |
| | `undetermined` | 待判断 | 缺信息、冲突、运算符无法解释、存在未决差异、待复核或多候选时不得判“不符合” |
| | `null` | — | 该维度没有对应的硬性需求时不做判断（仅待确认或无信息的 cell 会出现） |
| `comparison.stale_reason` | `requirement_changed` | 需求已变化 | 生效需求的集合变化，或任一生效需求晚于结果更新。读取时派生，不落库 |
| | `item_changed` | 档案信息已变化 | 历史参与房源的非 excluded 信息项数量变化，或其最新更新时间晚于结果 |
| | `dimension_changed` | 比较维度已变化 | `comparison_plans.updated_at` 晚于结果；该时间只在维度实际变化时更新 |
| | `[]` | 未过期 | `stale=false` 时为空数组；多个原因按上述顺序全部返回 |
| `comparison.dimension.source` | `default` | 系统默认 | 阶段四存储码。`(name,item_code)` 必须等于默认维度之一（租金 `rent_monthly`、押金 `deposit_amount`） |
| | `custom` | 用户自定义 | `item_code` 可选 |

> ResultCell 不含 M04 原始 `confirm_status`（P-3）；M04 的待复核与 M08 合同核验的重核无关。`comparison_results.stale_at/stale_reason` 两列保留但本期不写入，接口的 `stale`/`stale_reason` 均为读取时派生。

## 12. Agent 任务

| 枚举 | 码值 | 中文文案 | 说明 |
|---|---|---|---|
| `job.status` | `queued` | 排队中 | |
| | `running` | 执行中 | |
| | `succeeded` | 已成功 | 仅表示候选已落库，**不代表已确认** |
| | `failed` | 已失败 | 无业务写入 |
| | `needs_manual` | 需人工处理 | 提供手动录入入口 |
| | `cancelled` | 已取消 | 目标已删除 |
| `job.task_type` | `extract_material` | 材料信息提取 | P0 |
| | `extract_commitments` | 沟通承诺提取 | P0 |
| | `organize_observation` | 看房观察整理 | P0（可降级为手工） |
| | `extract_contract_items` | 合同十项检索 | P0（可后置） |
| | `summarize_comparison` | 比较摘要 | **P1 暂缓** |
| | `cleanup_material_file` | 清理材料文件 | P0（B1 保留） |
| | `suggest_issues` | 问题建议 | **P1 暂缓** |

## 13. 后台

| 枚举 | 码值 | 中文文案 | 说明 |
|---|---|---|---|
| `admin.overview` 无枚举 | — | — | 聚合计数 |
| `demo_scope` | `demo_only` | 仅演示数据 | 重置范围（A03/A04） |

---

## 14. 不阻塞冻结的已定事项

| 编号 | 事项 | 处理 |
|---|---|---|
| T-1 | 会话绝对有效期与闲置续期阈值 | 由服务端配置，不在本字典写死。客户端处理登录失效。不是未决阻塞项 |
| T-2 | 「不适用」 | 比较保留五值。本期不主动产出 `not_applicable`。不是未决阻塞项 |

已写入契约、不再作为未决项：信息项代码按开放目录处理（§5.1）；拆分后原项与兄弟项均为已确认（§7）；手填摘录存储为 `modified`（§10）；暂搁不可恢复为生效（见主契约需求接口）。
