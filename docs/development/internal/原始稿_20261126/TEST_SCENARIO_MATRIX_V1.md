# 测试场景矩阵 v1

> 层：L1 单元｜L2 服务/事务｜L3 API｜L4 Worker｜L5 Agent｜L6 流程｜L8 手工。
> 数据：FX=fixture｜SEED=种子｜TMP=测试构造｜REAL=真实文件。外部：无／假LLM／真LLM。

| 编号 | 场景 | 层 | 模块 · 接口 | 前置与步骤 | 预期结果 | 数据 | 外部 |
|---|---|---|---|---|---|---|---|
| TC-AUTH-01 | 注册成功并建会话 | L3 | M01 · AUTH-01 | 合法 email/密码/显示名；POST | 200 + Set-Cookie；`users` 新增；密码为 Argon2 哈希 | TMP | 无 |
| TC-AUTH-02 | 注册重复邮箱 | L3 | M01 · AUTH-01 | 同 email 二次注册 | 422 `VALIDATION_FAILED`，`details[0].issue=duplicate` | TMP | 无 |
| TC-AUTH-03 | 注册开关关闭 | L3 | M01 · AUTH-01 | `ALLOW_REGISTER=false`；POST | 403 `REGISTRATION_DISABLED` | TMP | 无 |
| TC-AUTH-04 | 登录/登出/会话失效 | L3 | M01 · AUTH-02/03 | 登录→取 Cookie→登出→再用旧 Cookie | 登出 204 且 `revoked_at` 置位；旧 Cookie 请求返回 401 `AUTH_EXPIRED` | TMP | 无 |
| TC-AUTH-05 | CSRF 缺失 | L3 | 全部写接口 | 不带 `X-CSRF-Token` 发送 PATCH | 403 `CSRF_INVALID` | TMP | 无 |
| TC-SEC-01 | 跨用户访问计划 | L3 | M02 · PLAN-03 | 用户 A 的 plan，用 B 的会话 GET | 404 `OVERREACH`（不得 403） | TMP | 无 |
| TC-SEC-02 | 跨用户上传/读材料 | L3 | M04 · MAT-02/04 | B 向 A 的 property 上传；GET 原文 | 404 `OVERREACH` | TMP | 无 |
| TC-SEC-03 | 跨用户改信息项 | L3 | M04 · ITEM-04 | B 确认 A 的 item | 404 `OVERREACH` | TMP | 无 |
| TC-PLAN-01 | 多计划隔离 | L2 | M02 | 建 2 计划各建 1 房源/需求；分别查询 | 各计划只返回自己的数据；计数一致 | TMP | 无 |
| TC-REQ-01 | 需求增改删暂搁 | L3 | M02 · REQ-01～04 | 新增→改→暂搁→删除 | `status` 依次 `active→shelved→deleted`；删除为软删（行仍在） | TMP | 无 |
| TC-REQ-02 | 暂搁不参与新比较/清单 | L1/L2 | M02/M10/M05 | 暂搁一条硬性需求；生成清单与比较 | 清单与比较结果不含该需求；历史结果不受影响 | TMP | 无 |
| TC-MAT-01 | 上传文本材料触发提取 | L3/L4 | M04+M11 · MAT-02/JOB-01 | 上传 .txt；轮询 job | 202 → material `pending`→`parsed`；job `queued→running→succeeded` | REAL | 假LLM |
| TC-MAT-02 | 超限与格式拒绝 | L3 | M04 · MAT-02 | 25MB 文件；`.exe` 文件 | 413 `PAYLOAD_TOO_LARGE`；415 `UNSUPPORTED_FORMAT`；原件不落库 | REAL | 无 |
| TC-MAT-03 | 一材料关联多对象 | L2 | M04 · MAT-09/10 | 同一材料 link 到 property 与 communication；再 unlink 其一 | 两条 link；unlink 后仅剩一条；材料本体不变 | TMP | 无 |
| TC-MAT-04 | 删除影响预览 | L3 | M04 · MAT-05 | 材料被 2 项引用，其中 1 项已确认 | `will_clear=1`、`will_keep=1`、`links` 完整 | FX | 无 |
| TC-MAT-05 | 墓碑删除＋解链＋断言置删 | L2 | M04 · MAT-06 | DELETE 材料 | `deleted_at/content_deleted_at` 置位；`material_links` 全 `unlinked_at`；断言 `source_status=deleted`；已确认值不变 | TMP | 无 |
| TC-MAT-06 | Worker 清理文件 | L4 | M11 · cleanup | 删除后让 Worker 领取 `cleanup_material_file` | 文件被删；`storage_key` 已清；任务 `succeeded` | TMP | 无 |
| TC-MAT-07 | 清理失败转人工 | L4 | M11 | 人为让删除抛错 3 次 | 任务 `needs_manual`；材料仍为墓碑；`storage_key` 可从 payload 取回 | TMP | 无 |
| TC-EXT-01 | 候选落库为待确认 | L2 | M07+M04 · JOB/MAT-08 | 假 LLM 返回 2 条候选（1 条摘录不可定位） | 仅 1 条入库，`confirm_status=pending`；`rejected_count=1` | 假LLM输出 | 假LLM |
| TC-EXT-02 | 提取失败走手动录入 | L3/L4 | M11+M04 · MAT-02/ITEM-02 | 假 LLM 连续抛错；任务终态 | job `needs_manual`；材料仍可读；手动录入生成 `pending` 项 | REAL | 假LLM |
| TC-ITEM-01 | 确认写基线与历史 | L2 | M04 · ITEM-04 | 对 pending 项 confirm（不带 value） | `confirmed`；`baseline_*` 有值；`information_history` 新增 `confirmed`；`version+1` | TMP | 无 |
| TC-ITEM-02 | 修改后确认保留原文 | L2 | M04 · ITEM-04 | confirm 带 `value` | 值为用户新值；断言 `excerpt` 仍为原始摘录；历史记录 `modified` | TMP | 无 |
| TC-ITEM-03 | 重复确认 409 | L3 | M04 · ITEM-04 | 对已 confirmed 再 confirm（旧 version） | 409 `STATE_ILLEGAL` 或 `VERSION_CONFLICT` | TMP | 无 |
| TC-ITEM-04 | 排除→差异休眠→恢复激活 | L2 | M04 · ITEM-05/06 | 有 open 差异的 confirmed 项 → exclude → restore | 排除后差异"休眠"（查询不返回 open）；恢复后重新激活 | TMP | 无 |
| TC-DIFF-01 | 新来源冲突不覆盖原值 | L2 | M04 · ITEM-04 + DIFF-01 | 对已 confirmed 项再确认一条不同值的候选 | 原基线不变；新建 1 条 `open` 差异；`has_open_difference=true` | TMP | 无 |
| TC-DIFF-02 | 差异四出口副作用 | L2 | M04 · DIFF-01 | 依次对 4 个差异执行 keep/adopt/split/uncertain | keep：基线不变、差异关闭；adopt：基线更新、旧断言 superseded；split：生成兄弟项；uncertain：差异仍 open | TMP | 无 |
| TC-DIFF-03 | 已有未决差异再并入 | L2 | M04 | 同一 item 第二次冲突 | **不新建**第二条 open 差异；新断言并入，保留各自来源 | TMP | 无 |
| TC-RCK-01 | 沟通版本实质修改→待复核 | L2 | M06+M04 | 已确认项来源于沟通 v1；追加 v2 改值 | 该项 `confirm_status=recheck`；基线不变；**不自动开差异**；历史 `recheck_entered` | TMP | 无 |
| TC-RCK-02 | 待复核四出口 | L2 | M04 · ITEM-07 | 对各 4 种 outcome 调用 recheck | keep→confirmed 基线不变；adopt→基线更新；split→建兄弟项；uncertain→仍 recheck 且开差异 | TMP | 无 |
| TC-RCK-03 | 处置前不自动解除 | L2/L3 | M04 | 进入 recheck 后重读详情、重跑任务 | `confirm_status` 仍为 `recheck`，无自动迁移 | TMP | 无 |
| TC-VIEW-01 | 清单生成三来源 | L2 | M05 · VIEW-02 | 存在有效需求/已确认项/待确认项/差异项 | 清单包含对应条目，`source_type` 正确 | TMP | 无 |
| TC-VIEW-02 | 清单编辑不被重算 | L2 | M05 · VIEW-04 | 编辑清单后重新 GET | 返回用户编辑后的内容，不按最新需求重算 | TMP | 无 |
| TC-VIEW-03 | 多次记录互不覆盖 | L2 | M05 | 同房源两次看房 | 两条记录独立；`checklist` 各自保存 | TMP | 无 |
| TC-VIEW-04 | 观察三处置 | L2 | M07 · CLAIM-01 | 条目分别 archive/issue/keep | archive→生成 confirmed 项＋断言；issue→建 Issue；keep→仅留记录、`available_for_verification=false`（非承诺） | TMP | 无 |
| TC-ISS-01 | 问题三态与关闭≠解决 | L2 | M09 · ISSUE-04 | tracking→resolved／closed_unresolved | 状态正确流转；关闭**不**改变任何信息项状态 | TMP | 无 |
| TC-COM-01 | 版本不可变 | L2 | M06 · COMM-04 | 追加新版本 | 旧版本内容与 `version_no` 不变；新版本成为 `current_version` | TMP | 无 |
| TC-CLM-01 | 五档处置 | L3 | M07 · CLAIM-01 | 5 个条目各执行一种 action | 各 disposition 正确；archive 回填 `resulting_item_id`；link_issue 回填 `resulting_issue_id`；看房条目调 link_issue 返回 422 | FX | 无 |
| TC-CLM-02 | 终态不可变 | L3 | M07 | 对 archived 条目再 dispose(ignored) | 409 `STATE_ILLEGAL`；同 action 重复返回 200 | TMP | 无 |
| TC-VER-01 | 十项初始化 | L2 | M08 · VER-02 | 发起核对（带 Idempotency-Key） | 同事务建 1 任务 + 10 行；重复提交返回同一 `verification_id` | FX | 假LLM |
| TC-VER-02 | 未检索到条款 | L2 | M08 · VER-03 | `found=false` 的项 | 返回 `display_hint="未检索到相关条款"`；不显示"缺失/违约" | FX | 无 |
| TC-VER-03 | 档案待确认时无法对照 | L2 | M08 | 对应档案项为 pending/excluded | `text_match=undetermined`；`display_hint="档案信息待确认，无法对照"` | FX | 无 |
| TC-VER-04 | D-100 资格装配 | L2 | M08 | 准备 6 种条目状态 | 仅 `archived` 与 `kept+commitment` 参与；后者 `role=communication_claim` 并标注 | FX | 无 |
| TC-VER-05 | 逐项处置持久 | L3 | M08 · VER-05 | accept/modify/ignore/manual 各一次 | 处置写入；全部非 pending 后任务 `completed` | FX | 无 |
| TC-CMP-01 | 生成快照 | L2 | M10 · CMP-07 | 2 套房源、3 维度 | 生成 `comparison_results`，含 `columns/rows/open_issue_count` | TMP | 无 |
| TC-CMP-02 | 少于两套拒绝 | L3 | M10 | 仅 1 套房源生成 | 422 `VALIDATION_FAILED` | TMP | 无 |
| TC-CMP-03 | 跨计划房源拒绝 | L3 | M10 · CMP-05 | 加入其他计划的房源 | 422；不写入关联表 | TMP | 无 |
| TC-CMP-04 | 维度增删排序 | L3 | M10 · CMP-04 | PATCH 替换维度数组 | `sort_order` 连续；顺序与请求一致 | TMP | 无 |
| TC-CMP-05 | stale 派生 | L2 | M10 · CMP-09 | 生成后改 item / 改需求 / 改维度 | `stale=true` 且 `stale_reason` 对应该原因；快照内容不变 | TMP | 无 |
| TC-CMP-06 | 快照不可变（列权限） | L2 | M10 + DB | 用 `app` 角色 UPDATE `comparison_results.snapshot` | 数据库拒绝（权限不足） | TMP | 无 |
| TC-CMP-07 | 重跑不覆盖 | L2 | M10 | 同方案再次 generate | 新增一条 result；旧 result 内容不变 | TMP | 无 |
| TC-AGT-01 | 双 Worker 不重复执行 | L4 | M11 | 两协程并发 claim 同一批任务 | 每个 job 只被执行一次 | TMP | 假LLM |
| TC-AGT-02 | 租约过期接管 | L4 | M11 | 模拟 worker 崩溃（不续租） | 租约到期后另一 worker 接管并完成 | TMP | 假LLM |
| TC-AGT-03 | 重试与退避 | L4 | M11 | 假 LLM 前 2 次抛错，第 3 次成功 | `attempt` 依次 1→3；退避生效；最终 `succeeded` | TMP | 假LLM |
| TC-AGT-04 | 三键幂等 | L2/L4 | M11 | 同 `enqueue_key` 重复入队 | 返回既有 job，`replayed=true`；断言不重复 | TMP | 无 |
| TC-AGT-05 | Agent 不得直写档案 | L5 | M11 | 假 LLM 返回候选后，检查业务表 | 只有候选/断言被写；无任何 `confirmed` 项；无基线 | 假LLM输出 | 假LLM |
| TC-ADM-01 | 重置不影响真实数据 | L2 | M12 · ADM-02 | 存在 `is_demo=false` 计划；执行重置 | 演示数据恢复初始；真实计划/房源/材料一行未变 | SEED | 无 |
| TC-ADM-02 | 概览不含正文 | L3 | M12 · ADM-01 | admin 请求概览 | 仅计数与任务健康；响应中无材料/合同/沟通正文 | FX | 无 |
| TC-ADM-03 | 非 admin 访问后台 | L3 | M12 | 普通用户请求 `/admin/*` | 404（不暴露存在性） | TMP | 无 |
| TC-E2E-01 | 链路 A | L6 | M01–M11 | 登录→建计划→房源→上传 txt→提取→确认→档案可见→（可选）比较 | 全链通过；档案区出现该值；来源三跳可查 | SEED | 假LLM |
| TC-E2E-02 | 链路 B | L6 | M01–M09 | 建沟通→提取承诺→五档→发起核对→逐项处置 | 全链通过；资格标注正确 | SEED | 假LLM |
| TC-E2E-03 | 删除追溯 | L6 | M04+M11 | 删除材料→Worker 清理→查档案与历史 | 原文 404；已确认值保留并标"来源不可查证"；历史含 `source_deleted` | SEED | 无 |

---

## 覆盖对照（需求 §8.3 场景一至八）

| 需求场景 | 对应用例 |
|---|---|
| 一 材料导入、提取和确认 | TC-MAT-01、TC-EXT-01、TC-ITEM-01/02、TC-E2E-01 |
| 二 新来源与已确认冲突 | TC-DIFF-01/02/03 |
| 三 看房记录与档案分离 | TC-VIEW-01～04、TC-RCK-01 |
| 四 多房源比较与历史结果 | TC-CMP-01～07 |
| 五 沟通记录与承诺审核 | TC-COM-01、TC-CLM-01/02、TC-E2E-02 |
| 六 固定十项合同核对 | TC-VER-01～05 |
| 七 材料删除与来源追溯 | TC-MAT-04～07、TC-E2E-03 |
| 八 模型或解析服务失败 | TC-EXT-02、TC-AGT-03、TC-MAT-07 |

## 待补场景（依赖 API 评审或团队确认）

| 场景 | 阻塞原因 |
|---|---|
| 材料解除引用的 UI 验证 | Q-API-1 未确认 |
| 需求暂搁恢复 | Q-API-2 未定义接口 |
| 审计查询 | ADM-06 本期不实现 |
| 比较摘要失败降级 | CMP-10 P1 暂缓 |
| 会话过期阈值边界 | T-1 阈值未定，暂只测"过期后 401" |
