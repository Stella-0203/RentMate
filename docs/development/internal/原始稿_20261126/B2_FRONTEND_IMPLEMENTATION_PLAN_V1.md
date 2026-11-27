# B2 前端页面组织方案 v1（讨论稿，非冻结）

> 依据：页面清单 33 页（27 前台＋6 后台，P0 21＋F02）、第一批页面详细设计（F01/F04–F08）、阶段六 §4、[API_CONTRACT_V1](../../API_CONTRACT_V1.md)、A4（`VITE_USE_MOCK`）。
> 本文**不替前端成员冻结方案**，仅提供推荐稿与备选对比。

---

## 1. 推荐方案（方案一）：6 条路由 + 复合页

| 路由 | 页面 | 承载内容 | 说明 |
|---|---|---|---|
| `/auth` | F01 登录 | 登录／注册双 Tab；F03 隐私说明为 Dialog | 未登录唯一入口 |
| `/plans` | F04 我的计划 | 自有计划与演示计划分区；F05 新建计划为 Dialog | 全局页头含账号菜单、计划切换器 |
| `/plans/:planId` | F06 计划工作台 | 计划信息、需求区（F08 内嵌可展开）、房源卡片列表、比较入口；F07 添加房源为 Dialog | 需求编辑内联，不跳页 |
| `/plans/:planId/properties/:pid` | F11 房源工作台 | **6 个 Tab**（见 §2），详情一律用 Drawer/Dialog/内联 | 唯一房源详情容器 |
| `/plans/:planId/comparisons/:cid` | F09/F10 | `?mode=config` 配置态、`?mode=result` 结果态 | 同一实体两态 |
| `/admin` | A01 概览 | Tab：概览／演示数据／任务监控（A03/A04/A05） | 独立布局，不与用户端共用页头 |

**URL 可直达原则**：登录、计划列表、计划工作台、房源工作台、比较结果、后台 6 处必须在地址栏可直达（可分享/可刷新），其余均为局部状态。

---

## 2. `/properties/:pid` 的 6 个 Tab

| Tab | 参数 | 承载页面 | 详情承载方式 |
|---|---|---|---|
| 档案 | `?tab=archive` | F12 四分区 | F13 候选：**内联展开卡片**（手机全屏 Drawer）；F14 差异：Drawer；F15 来源历史＋F18 原文：**同一个三段抽屉**（陈述／原文／历史）；F16 手动录入：Dialog |
| 材料 | `?tab=materials` | F17 列表＋上传 | 原文 Drawer（复用来源抽屉）；删除影响 F19 为 Dialog |
| 看房 | `?tab=viewings` | F20 列表（左/上）＋F21 记录（右/下） | 单次记录与列表同页；整理结果条目为内联卡片 |
| 沟通 | `?tab=communications` | F22 列表＋F23 详情 | 版本切换为详情内的分段控件 |
| 问题 | `?tab=issues` | F26 三态分列 | F27 为行展开（手机 Drawer），含依据与日志 |
| 核对 | `?tab=verifications` | F25 十项 | F24 发起为 Dialog（选合同材料或上传）；单项详情为 Drawer |

**不做单页 Tab 数量压缩**（已从早期 9 Tab 归并为 6，参考成熟房源系统做法：组内切换、单段呈现）。

---

## 3. 33 页承载方式总表

| 页面 | 承载 | 页面 | 承载 |
|---|---|---|---|
| F01 登录 | 路由 R1 | F16 手动录入 | Dialog |
| F02 注册 | R1 内 Tab | F17 材料列表 | Tab |
| F03 隐私说明 | Dialog | F18 原文 | 抽屉第三段 |
| F04 我的计划 | 路由 R2 | F19 删除影响 | Dialog |
| F05 新建计划 | Dialog | F20 看房列表 | Tab 内列表栏 |
| F06 计划工作台 | 路由 R3 | F21 单次看房 | Tab 内详情 |
| F07 添加房源 | Dialog | F22 沟通列表 | Tab 内列表栏 |
| F08 需求管理 | R3 内嵌区块 | F23 沟通详情 | Tab 内详情 |
| F09 比较方案 | R5 `mode=config` | F24 核对发起 | Dialog |
| F10 比较结果 | R5 `mode=result` | F25 十项核对 | Tab |
| F11 房源工作台 | 路由 R4 | F26 问题列表 | Tab |
| F12 档案总览 | Tab | F27 问题详情 | 行展开／Drawer |
| F13 候选确认 | Tab 内内联 | A01 概览 | 路由 R6 |
| F14 差异处理 | Drawer | A02 用户管理 | **不实现**（不进导航） |
| F15 来源历史 | 抽屉（三段复合） | A03 演示数据 | R6 Tab |
| — | — | A04 重置确认 | Dialog |
| — | — | A05 任务监控 | R6 Tab |
| — | — | A06 审计 | **不实现**（转 v1.1） |

**必须独立存在**：F01、F04、F06、F11、F10、A01（6 个）。
**合并**：F13→F12 内联、F14→Drawer、F15+F18→单抽屉、F20+F21→同页、F22+F23→同页、F26+F27→同页、F24→F25 按钮、F08→R3 内嵌、F05/F07/F16/F19/A04→Dialog、F02→Tab、F03→Dialog。

---

## 4. 共享组件清单（8 个 + 3 个基础）

| 组件 | 用途 | 使用页面 |
|---|---|---|
| `AppShell` | 页头、导航、计划切换器、全局任务提示 | 全部 |
| `PlanSwitcher` | 当前计划切换（Pinia context） | R3–R5 |
| `PropertyTabs` | 6 Tab 容器 + `?tab=` 同步 | R4 |
| `ItemBadge` | 差异／待复核／来源不可查证／低置信度 | F12/F13/F14/F18/F25/F10 |
| `SourceDrawer` | **三段抽屉**：陈述 → 原文 → 历史 | F12/F15/F17/F18/F25/F10 |
| `ClaimCard` | 条目卡（摘录＋处置按钮组，按 disposition 渲染） | F13/F21/F23/F25 |
| `JobStatus` | 任务态条（queued/running/succeeded/failed/needs_manual） | F17/F21/F23/F25/F10/F04 |
| `UploadPanel` | 拖拽/拍照/粘贴、格式与大小前置校验 | F17/F21/F23/F24 |
| `CompareTable` / `CompareScroll` | 桌面矩阵／移动横滚 | F10 |
| `ConfirmDialog` / `EmptyState` / `EnumText` | 二次确认／空态／枚举→文案 | 全部 |

---

## 5. Pinia 全局状态（只放 4 类）

| store | 内容 | 说明 |
|---|---|---|
| `auth` | 当前用户、登录态、CSRF token 获取状态 | 路由守卫依据 |
| `context` | 当前 `planId`／`propertyId`、计划切换 | 避免逐页透传 |
| `jobs` | 进行中的 job 注册表（`jobId → 状态`）、轮询调度 | 离开页面自动注销 |
| `ui` | 侧栏折叠、上次访问 Tab | 仅偏好 |

**页面数据不进 store**：一律组件内 `ref` + 组合式请求（阶段六 §4.2），避免全局缓存失效。

---

## 6. 页面 ↔ API 映射

| 页面 | 主要 API |
|---|---|
| R1 | AUTH-01/02/04 |
| R2 | PLAN-01/02、AUTH-03 |
| R3 | PLAN-03/04、REQ-01～04、PROP-01/02、CMP-01 |
| R4 `archive` | PROP-05、ITEM-01～09、DIFF-01、MAT-04（来源原文） |
| R4 `materials` | MAT-01～10、JOB-01/02 |
| R4 `viewings` | VIEW-01～07、CLAIM-01、JOB-01 |
| R4 `communications` | COMM-01～05、CLAIM-01、MAT-09 |
| R4 `issues` | ISSUE-01～06 |
| R4 `verifications` | VER-01～05、JOB-01 |
| R5 | CMP-01～09 |
| R6 | ADM-01～03 |
| 全局 | JOB-01/02、AUTH-04 |

> 契约评审若改名/改字段，**只影响 `api/client.ts` 与组件取值**，不影响路由结构。

---

## 7. Mock 与真实 API 切换（A4）

```
src/api/client.ts
  ├─ baseURL = import.meta.env.VITE_API_BASE
  ├─ if (import.meta.env.VITE_USE_MOCK === 'true') → fixture 路由表（mock/fixtures/_manifest.json）
  └─ else → fetch(baseURL + path)
```
- 页面**不感知**模式；`client` 返回同一 DTO 类型。
- Mock 未命中映射 → **抛错**，不返回空对象（避免掩盖缺陷）。
- 生产构建校验 `VITE_USE_MOCK !== 'true'`（CI 检查）。

---

## 8. 前端任务划分（对应 FE-0～FE-10）

| 任务 | 内容 | 前置 | 可并行 |
|---|---|---|---|
| FE-0 | 基座：路由、AppShell、client、Pinia、token、`useJobPolling`、Mock 路由表、组件骨架 | 契约 v1 | 否 |
| FE-1 | R1 认证＋R2 计划列表＋F05 弹窗 | FE-0 | 是 |
| FE-2 | R3 计划工作台＋F08 内嵌＋F07 弹窗 | FE-0/FE-1 | 是 |
| FE-3 | R4 外壳（PropertyTabs）＋`archive` Tab（F12/F13/F14/F15/F16） | FE-2、ITEM 契约 | 是 |
| FE-4 | `materials` Tab（F17/F18/F19） | FE-3 外壳 | 是 |
| FE-5 | `viewings` Tab（F20/F21） | FE-3 | 是 |
| FE-6 | `communications` Tab（F22/F23） | FE-3 | 是 |
| FE-7 | `issues` Tab（F26/F27） | FE-3 | 是 |
| FE-8 | `verifications` Tab（F24/F25） | FE-3 | 是 |
| FE-9 | R5 比较（配置态／结果态） | FE-2、CMP 契约 | 是 |
| FE-10 | R6 后台 | FE-0、ADM 契约 | 是 |

**优先完成（最早可端到端联调）**：FE-0 → FE-1 → FE-2 → FE-3（先只做"待确认区＋确认"） → FE-4。这四步完成后即可跑通集成点①（材料→候选→确认）。

---

## 9. 关键交互流程

**① 材料→候选→确认（集成点①）**
`F17 上传` → 任务条 running → `F12 待确认区`出现候选 → 点卡片展开（F13 内联）→ 确认/修改后确认/排除 → 有冲突则 F14 Drawer 四出口 → 回 F12 已确认区。

**② 待复核处置（D-104）**
`F12 待复核区` → 打开处置面板（并列：原值/基线、来源修改前、修改后、受影响来源） → keep/adopt/split/uncertain → 结果回写分区；`uncertain` 后仍显示待复核且带差异徽标。

**③ 沟通→五档→核对（链路 B）**
`F22 新建` → 版本出现 → `F23` 条目 `ClaimCard` 五档处置（含"关联已有问题"） → 仅保留的承诺标"单方陈述" → `F24` 发起核对 → `F25` 十项逐项处置。

**④ 比较**
`R3 比较入口` → `F09` 选 ≥2 房源、增删排序维度 → 生成 → `F10` 矩阵/卡片；输入变化后出现"可能过期"徽标（值来自后端 `stale`）。

---

## 10. 备选方案（方案二）与取舍

| 维度 | **方案一（推荐）** | 方案二 |
|---|---|---|
| 路由数 | 6 | 10（F13／F14／F10／F25 各自独立路由） |
| 单页复杂度 | 较高（档案 Tab 元素最多） | 低 |
| 跳转次数 | 少（内联/抽屉） | 多（每次确认/差异进出页面） |
| 移动端 | 需处理抽屉叠加层级 | 天然适配 |
| 组件复用 | 高（8 个共享组件） | 中 |
| 与契约的耦合 | 低（只依赖 DTO） | 低 |
| 主要风险 | 档案 Tab 可能过长、状态难维护 | 用户来回跳转，联调点变多 |

**推荐方案一**：与既有页面清单 §8.1/§8.3"不新增页面、用宿主页承载"的判断一致；B2 若后续被确认，可再补一份"档案 Tab 拆子组件"的细则。

**若 D8 档案 Tab 延期**：退化为方案二的最小版本——仅把 F13/F14 独立成路由，其余不变。

---

## 11. 待前端成员确认

| # | 问题 |
|---|---|
| 1 | 是否接受 6 路由＋复合页（方案一）？ |
| 2 | 档案 Tab 是否容纳"待确认候选＋差异＋来源"三件事，还是把差异拆二级页？ |
| 3 | 移动端抽屉叠加（差异抽屉在 Tab 之上）是否可接受？ |
| 4 | `SourceDrawer` 合并"陈述/原文/历史"三段是否符合阅读习惯？ |
| 5 | 是否采用"页面数据不进 store"的约定（Pinia 只放 4 类）？ |
