# RentMate 开发启动计划与任务分解

**性质**：阶段六开发计划的可执行性审查与修订稿；不修改阶段一至五正式文档与阶段六方案本身；不写代码。
**日期**：2026-11-22。
**依据**：阶段六《技术实现与部署设计说明》（§2.2、§10.1–10.6、§12、§13）、阶段五《模块接口与数据交互设计说明》、阶段四数据库设计、阶段一定向自检报告、《数据库定稿前局部问题核查补充报告》。
**标记**：【原文】＝阶段六已有安排；【修订】＝本稿调整；【归纳】＝交叉整理；【待决策】＝需项目组确认。

---

## 1. 结论摘要

1. **四周计划可行，但需三处调整**：①迁移分四批（0001 核心域 / 0002 档案 / 0003 记录与条目 / 0004 核对与比较），削减 A 的 W1 负载且满足外键创建顺序；②C2 拆分——A 专攻状态机与 Agent 关键路径，材料/条目 CRUD 端点移交 B；③第一条端到端闭环止于“候选确认入档”，比较生成移至 M3。
2. **C4/C5/C6/C8 的启动条件重新核定**：记录/清单/维度/问题 CRUD 只依赖 C1/C2 的表结构，可与 C2 并行开工；只有 organize/extract_commitments/资格展示依赖 C3/C5——原“全部等 C2 完成”过严。
3. **列级权限不降级**：双角色＋核心三表（comparison_results/information_history/verification_items 证据列）的 DB 保护为 P0；可降级的仅是覆盖范围（source_assertions 列级、审计界面）。
4. **C8 判定**：问题管理**属于 MDV**（承诺“转问题”是链路 B 的处置出口），最小范围＝创建/三态/列表；links 与日志精简。
5. **启动前必须锁定**：**部署方式已确认（本地 Compose＋局域网，2026-11-26，无需再决策）**、PG 大版本（首次迁移前）、模型服务商验证（W1 内）、迁移 0001 表清单（W1 中）。

---

## 2. 修订后的依赖关系与推荐顺序

### 2.1 依赖修正（相对阶段六 §10.1）

| 闭环 | 原依赖 | 修订后依赖 | 修正理由 |
|---|---|---|---|
| C4 看房 | C2 | **C4a 记录/观察＝C1（property 表）；C4b organize＝C3** | 记录/观察/清单只依赖房源与 viewing 表；仅 organize 异步依赖 pipeline |
| C5 沟通承诺 | C2/C3 | **C5a 记录/版本＝C2（communication 表）；C5b 条目/五档处置＝C3＋extraction 服务** | 记录/版本 CRUD 不依赖 Worker |
| C6 比较 | C2 | **C6a 方案/维度＝C1；C6b generate＝C2（effectiveValues）＋C1（需求快照）** | generate 读档案与需求，不依赖 C3 |
| C8 问题 | C2 | **C8a CRUD/三态＝C1（property 表）；C8b links→claims＝C5b** | 问题主表只依赖 property |
| C7 核对 | C5 | **C7a 任务/十项/逐项处置＝C2＋C3（材料+pipeline）；C7b 资格条目展示＝C5b** | 十项结构不依赖沟通条目；D-100 参与条目才依赖 |
| C2 | L0+C1 | **C2 结构＝迁移 0002（W1 D5，A）；C2 状态机/端点＝W2**；材料/条目 CRUD 端点由 **B 承担** | 降低 A 的 W2 关键路径负载 |

### 2.2 修订后依赖图

```mermaid
flowchart LR
  L0[L0 基础 A] --> L0F[L0-F 前端 C]
  L0 --> C1[C1 计划 B/C]
  C1 --> C2a[C2 结构迁移 0002 A]
  C1 --> C8a[C8a 问题 CRUD B]
  C2a --> C2b[C2 状态机/端点 A/B]
  C2a --> C4a[C4a 看房记录 B]
  C2a --> C5a[C5a 沟通/版本 B]
  C2a --> C6a[C6a 方案/维度 B]
  C2b --> C3[C3 Agent 提取 A]
  C3 --> C4b[C4b organize B]
  C3 --> C5b[C5b 条目/处置 B]
  C5b --> C7b[C7b 资格展示 B]
  C2b --> C6b[C6b generate B]
  C1 --> C6a
  C3 --> C9[C9 清理/后台 A/B]
  L0 --> C10[C10 部署 C]
```

### 2.3 三阶段推进表（可开始 / 可独立完成 / 可联调验收）

| 闭环 | 可开始开发 | 可独立完成（不依赖他人） | 可联调验收 |
|---|---|---|---|
| L0/L0-F/C10 | W1 D1 | W1 | M1 起持续 |
| C1 计划/需求 | W1 D2 | W1 | M1 |
| C2 结构迁移 | W1 D4（0002） | W1 末 | — |
| C2 状态机/端点 | W2 D1 | W2 前半 | M2 |
| C3 Pipeline/Worker | W2 D1（表在 0002） | W2 后半 | M2 末 |
| C8a 问题 CRUD | W1 D4（仅 property FK） | W2（B 空闲段） | M3 |
| C4a/C5a 记录/版本 | W2 D1（迁移 0003 后） | W3 前半（B） | M3 |
| C6a 方案/维度 | W2 末 | W3 前半（B） | M3 |
| C3 接入 organize/commitments/contract | W3 D1（C3 后） | W3 | M3 |
| C5b/C7b 资格展示 | W3 | W3 | M3 |
| C6b generate | W3 D1（档案读取就绪） | W3 | M3 |
| C9 种子/重置/清理 | W3 末 | W4 | M4 |
| 列级权限 | W1 init_roles.sql 起草；W4 落实核对 | W4 | M4 |

---

## 3. 三人团队 W1–W4 分工与工作量风险

### 3.1 修订后分工矩阵（★＝主责，○＝参与）

| 周 | A（后端核心/Agent） | B（业务后端/文档） | C（前端/部署/原型） | 工作量评估 |
|---|---|---|---|---|
| W1 | ★L0 脚手架/迁移 0001（**仅核心表**）/auth/错误日志；★模型 API 验证 | ○迁移评审；★planning/property/issue CRUD 端点；★PG 版本确认；说明书目录 | ★Vue 骨架/登录/路由/API Client＋`VITE_USE_MOCK`＋fixture（A4）；★本地 Compose 与局域网访问（§9.3） | A 偏重（迁移+auth）→迁移分批缓解 |
| W2 | ★C2 状态机（confirm/exclude/restore/recheck/difference）；★C3 jobs/Worker/Pydantic AI/extract_material | ★C2 材料条目 CRUD/History 端点；★C4a/C5a 记录版本端点；C8a | ★链路 A 前端（材料/候选/确认/差异）；墨刀链路 A | **A 为关键路径周**；B 分担 C2 端点后 A 聚焦 pipeline；C 中等 |
| W3 | ★pipeline 接入 organize/commitments/contract；★cleanup 任务 | ★C5b 处置/C6b generate/stale/C7b 资格/C8b links/十项处置 | ★链路 B 前端/比较矩阵与卡片/十项页/任务中心；墨刀链路 B | B 高峰（四闭环）；A 中；C 高峰（页多但组件复用） |
| W4 | ★列级权限落地/清理任务完善/巡检/备份演练 | ★admin/种子重置/E2E 脚本/两份说明书汇编 | ★移动适配/任务中心/原型收尾/博客/验收组织 | 三人均衡；文档为共同交付 |

**工作量风险判定**：修订后无“单人单周不可完成”的峰值；剩余风险为 **A 的 W2 关键路径**（pipeline+Worker 是全项目技术风险最高点）——缓解：B 在 W2 承担 C2 端点与记录类 CRUD；Pydantic AI 验证前置到 W1；Agent 输出 Schema 在 W1 末冻结（契约先行）。

**分工可行性结论**：A/B/C 分工**可以支撑四周计划**，前提是接受上述三处调整；不需要加人。若 W2 末 C3 仍未通（模型验证失败且 SDK 退回也不可用），触发降级预案 §6（链路 A 手动录入演示模式），不延长工期。

### 3.2 单点依赖与冲突

- A 是 C2/C3/C9 的单点——缓解：接口契约 W1 末冻结；B 可接手材料/条目端点；状态机单测由 B 互审。
- C 是前端单点——缓解：MDV 页优先、组件复用（ClaimCard/Badge/JobStatus 三组件覆盖 60% 页面）、Admin 后置。
- B 的 W3 四闭环高峰——缓解：C4a/C5a/C6a 在 W2 已完成数据层，W3 只剩端点＋联调。

### 3.3 C2 的 A/B 职责边界与交接契约（新增）

| 归属 | 内容 | 说明 |
|---|---|---|
| **A** | `archive/domain.py`（状态机/资格派生/基线规则）、`command_service.py`（confirm/modifyConfirm/exclude/restore/resolveRecheck/resolveDifference）、`models_items.py`（information_items/source_assertions/information_history/difference_*）、复合 FK 迁移 | 追溯链核心，写路径唯一入口 |
| **B** | `material_service.py`（上传/列表/详情/删除墓碑事务＋清理入队）、`query_service.py`（ItemQuery/MaterialQuery/History 查询）、`models_material.py`（materials/material_links）、materials/条目读取类端点 | 调用 A 的写服务完成状态迁移 |

**交接契约（冻结签名，W1 末评审）**：
1. `ArchiveCommand.markAssertionsDeleted(material_id)`——B 的删除事务调用（同事务置断言 deleted/摘录清空）；
2. `ArchiveCommand.confirm/modifyConfirm/exclude/restore`——仅 A 实现状态迁移，B/C 端点转发；
3. DTO 归属：命令 DTO 由 A 定义（`schemas_core.py`），查询/列表 DTO 由 B 定义（`schemas_read.py`）；
4. 共同修改文件消解：`api.py` 拆为 `api_material.py`(B)/`api_items.py`(A)；`models.py` 按上表拆两文件，无共同编辑区。

### 3.4 工作量复核与关键路径（新增）

- **W2**：A＝状态机＋pipeline＋Worker（关键路径，高）；B＝材料端点＋C4a/C5a＋迁移 0003（中）；C＝链路 A 页面＋墨刀（中高）。结论：A 聚焦后可行。
- **W3**：B＝dispose/generate/stale/资格/C7b/C8b（高，但均为端点＋派生逻辑，无算法难点）；A＝pipeline 三任务接入＋cleanup（中）；C＝链路 B 页面＋比较/十项（高，靠 ClaimCard/Badge/JobStatus 复用）。
- **W4**：A＝权限核对/巡检/备份演练（低中）；B＝admin/种子/E2E/说明书（中高，文档建议 W3 起步汇编）；C＝移动适配/原型收尾/博客（中）。
- **可能挤压的交付物**：说明书汇编（B，W4）——缓解：W3 起按 §11.1 映射逐章填充；移动端细节（C）——已列可推迟。
- **关键路径**：L0 → C2 状态机 → C3 pipeline → M2；任何 C2/C3 延误直接顺延 M2，B/C 的并行任务不受影响。

---

## 4. M1–M4 修订周计划

### M1（W1）：T0 可访问

- **打通**：本地部署链（Compose/局域网访问）＋认证＋计划/房源 CRUD＋迁移 0001＋模型 API 验证。
- **交付物**：仓库/Compose/CI、迁移 0001（users/user_sessions/audit_logs/rental_plans/requirements/properties/issues/agent_jobs——核心域，全部 FK 可同文件创建）＋迁移 0002（materials/material_links/information_items/source_assertions/information_history/difference_records/difference_record_assertions——档案域，W1 D5）、登录、前端骨架＋Mock、`init_roles.sql`、模型验证记录。
- **验收标准**：**局域网内可登录**（`http://<主机IP>/`）；建计划/房源/问题落库；CI 绿；结构化输出验证通过（或触发 SDK 退回决策）。
- **前置**：**部署方式已确认，无外部采购前置**；PG 大版本确认（D-2）。

### M2（W2）：链路 A 演示（Agent 核心闭环）

- **打通**：上传→解析→enqueue→Worker→Pydantic AI→L1–L3→候选落库→**用户确认（L4/L5）→正式入档**；差异开启与处理；失败回退（needs_manual→手动录入）。
- **M2 补齐（C8）**：问题三态转换（PATCH status）与依据关联（issue_links→material/information_item；迁移 0002 已就绪）。
- **交付物**：materials/items/assertions/history/differences 端点；状态机＋单测；Worker＋pipeline＋Prompt v1；前端材料/候选/差异页；墨刀链路 A。
- **验收标准**：上传 txt→候选出现（≤60s）→确认后档案可见→重复确认 409→来源抽屉三跳可溯→Agent 失败回退演示→跨用户 404。

### M3（W3）：双链路＋比较＋核对

- **打通**：沟通版本→自动提取→五档处置（archive/issue/keep/ignore）；看房→organize→处置；问题三态；比较 generate（快照/徽标/stale）；核对两步式＋十项＋资格分档展示。
- **交付物**：上述端点＋前端沟通/看房/问题/比较/核对页；摘要任务（可推迟到 W4）。
- **M3 完成（C8b/C5b 联调）**：issue_links→extracted_claim 依据、issue_logs、双链路处置出口（看房/沟通条目→问题）联调；D-100 资格派生在核对页展示。
- **验收标准**：链路 B 端到端（沟通→承诺→核对逐项）；比较快照＋过期标记；D-100 三类身份展示正确；忽略条目不参与。

### M4（W4）：验收版

- **交付物**：后台 A01／A03／A04／A05 四页（D-103；A02／A06 保留设计不实现）、演示种子/重置、cleanup 任务完善、列级权限核对、E2E 脚本、移动适配、两份说明书 PDF、博客素材、备份演练。
- **验收标准**：验收场景一至八通过；**局域网稳定运行**；备份恢复演练完成；越权/幂等专项通过。

---

## 5. 第一条端到端闭环（修订）与扩展路径

- **修订**：第一条闭环止于 **“候选确认→正式入档”**（M2 验收即闭环）；**比较生成移至 M3**，不再作为首闭环组成（原 §10.5 含比较，现按“不让比较阻塞 Agent 核心链路”要求调整）。
- **闭环清单（M2）**：登录→建计划→建房源→上传 txt→自动提取→轮询→候选确认 1 条（L4/L5）→档案可见→（异常）Agent 失败→needs_manual→手动录入。
- **扩展顺序**：差异处理→看房→沟通承诺→问题→比较→核对→摘要→后台/演示重置。
- 每步扩展均复用同一 pipeline/状态机/授权骨架，不新增基础设施。

---

## 6. MDV 范围与功能降级边界

### 6.1 MDV 判定（修订）

- **C8 问题管理属于 MDV**：依据——链路 B 处置“创建问题”与看房处置出口均指向 Issue；验收场景覆盖问题跟踪。**最小范围**：创建/三态/列表/详情；links 与日志精简为仅支持 claims/material 依据。
- 其余 MDV 组成维持阶段六 §10.4 原清单（含 C4“看房记录＋整理”、C6“比较生成”、C9“种子/重置”）。

### 6.2 降级边界（修订后）

| 项 | 是否可降级 | 降级方式 | 底线 |
|---|---|---|---|
| 比较摘要 | ✓ 可推迟 | 按钮置灰“暂未生成” | 快照/过期机制不变 |
| 移动端卡片细节 | ✓ | 表格横滚＋首列固定 | 375px 可操作 |
| 审计界面 | ✓ | DB 保留审计行 | 审计仍只 INSERT |
| shelve UI | ✓ | API 保留，UI 后置 | shelved 过滤规则不变 |
| **列级权限双角色** | **核心三表不降级**；source_assertions 列级权限同样保留（app 仅可 UPDATE source_status/excerpt/superseded_by，内容/载体/时点列无 UPDATE 权限） | 可降级部分仅审计 UI | 角色分离＋追加表只读＋comparison_results 快照保护必须 DB 级；来源证据内容不可变性由 DB 列权限保证，不退化为纯应用守卫 |
| **链路 B 提取** | ✓ 可降级为手工摘录 | 十行手工＋处置 | 墓碑/追溯/确认边界不变 |
| **绝对不可降级** | — | 用户确认入档（L4/L5）、来源追溯链、三键幂等、数据隔离、快照不可变、墓碑删除语义 | 任何降级不得触碰 |

---

## 7. 开发启动前必须确定或验证的事项

| # | 事项 | 类型 | 截止 | 负责 |
|---|---|---|---|---|
| 1 | ~~部署区域/域名/备案~~ | **【已确认 · 2026-11-26】** | 已关闭 | 本地 Docker Compose＋校园网局域网，不采购/不备案 |
| 2 | PostgreSQL 大版本 | 【待决策】 | W1 首次迁移前 | 项目组（A 建议 16/17） |
| 3 | 模型服务商兼容验证（阶段二 §8.6 清单） | 【待验证】 | W1 D3 | A |
| 4 | 迁移 0001/0002 表清单与复合 FK 冻结（0003/0004 随闭环） | 技术确定 | W1 D4 | A/B 评审 |
| 8 | 材料删除顺序确认（先入队清理任务并固化 storage_key，后清列） | 技术确定 | W2 材料删除实现前 | A（阶段四 §3.4.1 已定） |
| 5 | `Idempotency-Key`/错误码/响应包络契约评审 | 技术确定 | W1 D3 | A/B/C |
| 6 | 注册策略（开放/邀请） | **【已确认 · D-105】** | 已关闭 | 项目组：开放基础注册；`ALLOW_REGISTER` 开关控制，演示账号并存 |
| 7 | Pydantic AI v2 小版本锁定 | 技术确定 | W2 D1 | A |
| 9 | W1 模型验证验收内容：真实 API＋结构化输出（3–5 个 Schema）＋解析失败重试＋429/5xx/超时分类＋长中文文本＋版本锁定；单任务 <60s、一次通过率 ≥90% | 【待验证】 | W1 D5 | A |

---

## 8. 仍然存在的风险

| 风险 | 等级 | 缓解 |
|---|---|---|
| A 的 W2 关键路径延误 | 高 | B 分担 C2 端点；Schema 契约 W1 冻结；必要时触发链路 A 手动模式降级 |
| C 前端 20 页 | 中高 | MDV 页优先；三组件复用；Admin 后置 W4 |
| 模型输出质量 | 中 | 五层校验＋人工兜底＋演示覆盖失败路径 |
| 局域网访问受限（跨网段/防火墙） | 中 | 提前确认端口与同网段；D2 完成部署复演 |
| 双角色权限与 ORM 冲突 | 低中 | 只 UPDATE 脏字段；W1 init_roles 预演 |

**四周可行性结论**：在上述调整下可行；不需要延长工期，也不需要加人。若 W2 末 C3 未通且 SDK 退回仍不可用，按 §6 降级（链路 A 手动演示模式）保 M3/M4，不推期。

---

## 9. 与阶段六原文的差异说明（本稿修订点）

1. 迁移 0001 缩减为核心表，archive/communication 等迁移按闭环分期（原文为单次 0001 全量）。
2. C2 拆分：材料/条目 CRUD 端点由 A 移交 B；A 聚焦状态机＋Agent 关键路径。
3. C4/C5/C6/C8 依赖拆分为 a/b 两段，启动条件提前。
4. 第一条端到端闭环移除比较生成（原 §10.5 为可选步骤，现明确移至 M3）。
5. C8 判定为 MDV 组成（最小范围），修正阶段六 §10.4 未逐字列出的不完整表述。
6. 列级权限：核心三表 P0 不降级；source_assertions 列级与审计界面列为可降级——细化阶段六 §8.5。
7. 其余（架构基线、模块划分、部署形态、D-100 资格、三键幂等、五层校验）全部继承阶段六原文。

---

## 10. 本轮修订摘要与交叉检查（2026-11-21）

**修订内容**：①迁移分四批并明确各表归属与创建顺序（0001 核心域含 issues/agent_jobs；0002 档案域；0003 看房/沟通/条目；0004 核对/比较；source_assertions 跨域 FK 在 0003 补建）；②C8 三段交付（M1 创建落库 / M2 三态与依据 / M3 claim 依据与联调）；③A/B 的 C2 职责边界与交接契约（api/models/DTO 按属主拆文件，markAssertionsDeleted 冻结签名）；④工作量复核（W2 A 关键路径由 B 分担缓解）；⑤§6.2 修正：source_assertions 列级权限不降级（仅 status/excerpt/superseded_by 可更新），来源证据内容不可变性保持 DB 级；⑥§7 增补模型验证验收内容与材料删除顺序确认。

**交叉检查结果**：enqueue_key/dedupe_key/总执行 3 次在阶段二/三/四表述一致；M1/M2/M3 验收不早于对应功能交付；阶段四保护矩阵未被本计划削弱；未发现新增业务规则冲突。阶段一至六正式文档本轮均未修改。

---

## 11. 2026-11-26 基线收敛增补（D-103～D-105）

本轮三项阶段决策（详见《RentMate Alpha 基线决策记录_2026-11-26.md》）对本计划的增补如下。

### 11.1 任务增补

| 任务 | 归属闭环 | 涉及模块 | 前置依赖 | 责任 | 验收 |
|---|---|---|---|---|---|
| T-103a A01 概览 + `GET /admin/overview` | C9 | admin／前端 | admin 守卫 | B（接口）／A（页面） | 聚合计数正确，页面不含材料正文 |
| T-103b A03/A04 重置与确认 + `POST /admin/demo/reset` | C9 | admin、seed | `seed_demo.py` 可运行 | B | 重置恢复初始且不影响 `is_demo=false` 数据 |
| T-103c A05 任务监控 + `GET /admin/jobs` | C9 | admin、agent | `agent_jobs` 可查 | B | 可列状态/错误码/`needs_manual`，可跳回对象 |
| T-104a `POST /items/{iid}/recheck` | C2 扩展 | archive | `resolveRecheck`、状态机 | 项目负责人 | 四出口副作用正确；处置前保持待复核 |
| T-104b F12 待复核处置面板 | C2 扩展 | 前端 archive | T-104a 契约（D2 冻结） | A | 原值/基线/来源前后内容并列，四按钮可用 |
| T-104c 沟通版本实质修改→待复核触发链 | C5 扩展 | communication + archive | 版本比对、断言 superseded | 项目负责人 | 基线不变、不自动开差异 |
| T-105a 注册页 F02 | L0-F 扩展 | 前端 auth | `/auth/register` | A | 校验与错误提示正确 |
| T-105b `POST /auth/register` + Argon2 + 唯一校验 | L0 扩展 | identity | `users.email` 唯一约束 | 项目负责人 | 重复 422；库内无明文 |
| T-105c 注册开关与演示账号并存 | L0 扩展 | identity、seed | 环境变量 | 项目负责人 | 关闭后注册不可用，登录不受影响 |

### 11.2 排期落点

- T-105a/b/c 并入 **M1**（与 auth 同批，增量约 0.5 人日）。
- T-104a/b/c 并入 **M2 末至 M3 初**（依赖 archive 状态机与沟通版本），不得晚于 M3 验收。
- T-103a/b/c 并入 **M4**，替换原"admin 5 页"口径；A02／A06 不在本轮交付，**不得从任务清单删除其设计引用**。

### 11.3 对 §7"启动前必须确定"的更新

§7 第 6 项（注册策略）已由 D-105 关闭；第 1、2 项（部署区域、PG 大版本）维持待决策；其余不变。
