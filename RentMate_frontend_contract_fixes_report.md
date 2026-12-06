# RentMate 前端契约修正报告（W4 后）

日期：2026-12-06
范围：E1、E2、E3、E5、E6（仅前端与 Mock 开发数据）

## 1. 实际前端 Git 分支及基线 SHA

| 项 | 值 |
| --- | --- |
| 仓库 | `D:\Rentmate` |
| 分支 | `dev/frontend` |
| 交付基线 HEAD | `783fd175dfb2d72093b50be0246c7a70b5d195de`（`783fd17 完成RentMate前端全面适配与业务功能开发`） |
| 远程基线 | `origin/dev/frontend` 在交付前复核为 `783fd175dfb2d72093b50be0246c7a70b5d195de` |
| 本次交付 | 8 个代码/Mock 文件 + 本报告，作为同一提交交付 |
| 最终 commit SHA | 见最终交付说明或 `git log -1 --format=%H`；本文件不自引用提交 SHA |
| 未跟踪用户文档 | 2 个任务前已存在的用户文档，未修改、未纳入提交 |

## 2. 修改文件清单

| 文件 | 涉及项 |
| --- | --- |
| `frontend/src/utils/materials.ts` | E1 |
| `frontend/src/components/property/MaterialsTab.vue` | E1 |
| `frontend/src/components/property/MaterialLinkDialog.vue` | E2 |
| `frontend/src/utils/upload.ts` | E3 |
| `frontend/src/components/property/MaterialUploadPanel.vue` | E3 |
| `frontend/src/components/property/VerificationsTab.vue` | E5（含多 Job fail-closed 加固） |
| `frontend/src/api/mock/routes.ts` | E1/E2/E3/E5 的 Mock 契约对齐 |
| `mock/fixtures/material_links.json` | E2：补充 M08 trusted link 演示数据 |
| `RentMate_frontend_contract_fixes_report.md` | 本交付报告 |

说明：Mock 修改仅是让本地开发数据与后端 W4 规则一致，用于真实接口不可用时的前端验证，**没有用 Mock 绕过任何真实后端问题**，真实 API 分支逻辑未增加 Mock 回落。

## 3. E1–E6 处理结果

### E1：支持 `extraction_failed` 材料重新提取 —— 已完成

- `utils/materials.ts` 的 `canOfferReextract` 允许：
  - `parse_status = parsed`
  - `parse_status = extraction_failed`
  - 仍排除已删除、图片、`parse_failed`、`pending`、`stored`。
- `MaterialsTab.vue` 的“重新提取”按钮显示条件统一使用该谓词；`canReextract` 继续保留“当前提取 Job 为 queued/running 时禁用”的防重复逻辑。
- 保留既有加载状态、防重复点击、`Idempotency-Key`、错误反馈和 409 提示。
- Mock `POST /materials/{mid}/extract` 同步允许 `extraction_failed`，与后端 W4 规则一致。

验证结果：
- `parse_failed` 材料不显示重新提取入口（初始 fixture 实测）。
- 临时将 fixture 材料改为 `extraction_failed` 后：按钮显示且可点击；确认后返回成功，卡片变为“已解析”并显示“提取任务已完成，材料状态已刷新”。
- 测试后 fixture 已恢复，最终 diff 不包含该临时改动。

### E2：移除公开 `verification_task` 材料关联选项 —— 已完成

- `MaterialLinkDialog.vue`：
  - 公开“目标类型”下拉过滤掉 `property` 与 `verification_task`；
  - 删除原 `verification_task` 目标列表加载分支（仅保留被外部注入时返回空列表的安全分支）；
  - 已存在的 `verification_task` 引用显示为“核对任务自动关联”，**不渲染“解除引用”按钮**；
  - `unlinkLink` 增加 trusted link 守卫，即使被程序化调用也拒绝公开解除；
  - 建立关联说明文案移除“核对任务”。
- Mock：
  - 公开 `POST /materials/{mid}/links` 对 `verification_task` 返回 404；
  - 公开 `DELETE /materials/{mid}/links/{target_type}/{target_id}` 对 `verification_task` 返回 404；
  - `mock/fixtures/material_links.json` 增加材料 003 → 核对任务的 trusted link，用于展示“只读关联”；
  - M08 内部 trusted link 的模型/流程未改动，也未修改后端 `_UNVERIFIED_TARGETS`。

验证结果：
- 租赁合同材料关联弹窗的“目标类型”仅显示：沟通记录、看房记录、看房观察、问题。
- 当前引用区显示“核对任务 / 合同核对任务 / 核对任务自动关联”，且没有解除按钮。
- 普通“问题”关联可正常建立，也可正常解除（建立后出现解除按钮，确认解除后从当前引用消失）。
- 通过页面模块脚本直接调用 Mock API：公开 `POST` 与 `DELETE` 的 `verification_task` 关联均返回 404。

**待核对项（未写成已完成）：** Mock 公开 `POST` 返回 `404 OVERREACH`，公开 `DELETE` 返回 `404 NOT_FOUND`；真实 W4 后端公开 DELETE 的正式 `code` 尚无法从本地可见后端确认。前端只按 404 处理，页面行为不受影响，但这不代表 Mock 与真实 W4 错误码已经完全一致。

### E3：粘贴文本支持 `original_filename` —— 已完成

- 前端表单原有文件名输入保留，新增：
  - `MAX_PASTED_FILENAME_LENGTH = 200`；
  - `validatePastedMaterialFilename`，超长返回“材料名称不能超过 200 个字符”；
  - 输入框 `maxlength=200`、字数提示、留空提示“留空则为 paste.txt”；
  - 提交前校验，错误显示在输入框下方，编辑时自动清除。
- `buildPastedMaterialBody` 原有逻辑继续把非空名称传入 `original_filename`，空值不传、由后端回落 `paste.txt`；未改变字段名，也未把展示名当存储键。
- Mock 粘贴文本默认名从“粘贴文本.txt”改为 `paste.txt`，并增加 200 字符校验，与后端 W4 一致。

验证结果：
- 程序化填入 201 字符名称并保存：显示“材料名称不能超过 200 个字符”，未创建材料。
- 填入“房东聊天记录.txt”保存：材料列表出现同名材料，证明请求携带了 `original_filename`。
- 留空名称保存：材料列表出现 `paste.txt`，原粘贴流程可用。

### E5：重新核对入口按关联 Job 状态控制 —— 已完成（含多 Job fail-closed）

- `VerificationsTab.vue` 不再仅依据 `task.status === "processing"` 展示入口，新增：
  - 选中任务后调用 `GET /jobs?target_type=verification_task&target_id={vid}`；
  - **只统计 `task_type === "extract_contract_items"` 的 Job**，其他类型 Job 不参与数量判断；
  - **合同 Job 数量必须恰好为 1，才进入状态判断**；
  - 数量为 0：不显示入口，提示“尚未读取到检索任务”；
  - 数量大于 1：不显示入口，提示“检索任务状态异常（存在多个合同任务）”，**不取最新一条**；
  - 唯一 Job 只有 `failed` / `cancelled` 才显示“重新核对”；
  - `queued`、`running`、`succeeded`、`needs_manual` 等状态不开放入口，并显示当前 Job 状态提示；
  - Job 查询失败、404、空响应时 fail-closed，不展示入口；
  - 保留 `taskJobsSeq` / `taskSeq` 防竞态、点击前 `canRecheck` 二次校验，409 后重读任务与 Job 收回过期入口；
  - 刷新任务列表时同步刷新关联 Job 状态。
- Mock `POST /verifications/{vid}/recheck` 同步后端规则：completed/closed/无 Job/非 failed-cancelled 均返回 409；成功时为新任务创建 queued Job。

验证结果（Mock）：
- Job `needs_manual`：不显示“重新核对”，提示“检索任务状态：需人工处理；仅失败或取消时可重新核对。”
- 唯一 Job `failed`：显示“重新核对”。
- 唯一 Job `cancelled`：显示“重新核对”。
- 唯一 Job `running`：不显示，提示执行中。
- 唯一 Job `succeeded`：不显示，提示已成功。
- 唯一 Job `queued`：完成一次真实重核流程后，新任务为 queued，入口不显示；任务列表从 1 变为 2，旧任务关闭。
- 合同 Job 数量为 0：不显示入口，显示“尚未读取到检索任务”。
- 合同 Job 数量为 2（均为 failed）：不显示入口，显示“检索任务状态异常（存在多个合同任务）”。
- 同一目标存在 1 条非 `extract_contract_items` 的 failed Job：合同 Job 仍按 0 条处理，不显示入口，证明其他类型 Job 未纳入数量判断。
- 上述多 Job/0 Job 场景通过运行时修改 Mock 内存数据验证，未修改 Mock 文件；测试后刷新页面已恢复默认 fixture。

### E6：`cleanup_target_invalid` 错误码兼容 —— 前端无代码改动，后端待办保留

- 已核查：前端没有基于 `error_code` 的兜底映射；`AdminPage.vue` 直接展示后端 `error_summary`，不展示 `error_message`。
- 普通用户 Task/Job 页面（`JobCenterDrawer.vue`、`MaterialDetailDrawer.vue`、`MaterialsTab.vue`）会逐字展示 `Job.error_message`。
- 当前可见后端 `a25543d` 的 `last_error` 写入异常类名或静态 code/文案，未发现原始异常消息、文件路径或堆栈；但 W4 `c1d923d` 不在本地对象库，无法确认 W4 的 `cleanup_target_invalid` 路径。
- 未新增错误码映射或错误处理架构，避免覆盖后端安全摘要。
- **仍待后端完成/确认：** `cleanup_target_invalid` 的 `error_summary` 白名单补充，以及 W4 各 Job 的 `error_message` 仍不包含原始异常或内部路径。

## 4. 测试命令及结果

| 命令/场景 | 结果 |
| --- | --- |
| `cd frontend && npx vue-tsc --noEmit` | 通过，退出码 0 |
| `cd frontend && npx vite build` | 通过，退出码 0；存在既有 chunk >500 kB 警告 |
| `git diff --check` | 通过，退出码 0（仅 CRLF 提示） |
| E1/E2/E3/E5 浏览器 Mock 场景 | 通过 |
| E5 多 Job / 0 Job / 其他类型 Job 浏览器场景 | 通过 |
| E5 查询失败路径 | 代码审查通过；未做断网注入测试 |
| 真实后端 W4 API 验证 | **尚未完成** |

说明：项目未配置组件/页面单元测试框架（`package.json` 无 test 脚本），本次使用真实浏览器交互验证；未新增测试框架。真实后端 W4 联调不作为本次前端交付的已完成项。

## 5. 未完成事项及原因

1. **真实后端 W4 联调未执行**：本工作区 `backend/` 仅有骨架代码；`origin/dev/backend` 当前可见 HEAD 为 `a25543d`，未包含任务描述中的 W4 修正（如 `PasteIn.original_filename`、公开 DELETE 对 `verification_task` fail-closed、`cleanup_target_invalid`），任务描述的 `c1d923d` 不在本地对象库中。因此本次以任务说明为契约依据，验证均在 Mock 完成。
2. **E6 后端白名单与 error_message 安全性**：按任务要求不由前端代替后端补齐；W4 的 `cleanup_target_invalid` 摘要白名单及 `error_message` 内容仍需后端确认。
3. **公开 DELETE 的 Mock 错误码**：Mock 返回 404 `NOT_FOUND`，公开 POST 返回 404 `OVERREACH`；前端只按 404 处理，不影响展示。真实 W4 公开 DELETE 的正式 `code` 待后端确认，不能表述为已完全一致。
4. **默认演示数据的重核入口**：fixture 中核对任务关联 Job 为 `needs_manual`，按 W4 规则本来就不允许重核；默认演示页不会显示“重新核对”，这是正确行为。

## 6. 是否可以进入 integration 集成阶段

**前端侧可以进入 integration 集成阶段，但不能表述为完整系统联调已通过。**

- 前端 E1/E2/E3/E5（含多 Job fail-closed）已按任务描述的后端 W4 语义完成，类型检查与构建通过；
- E6 不阻塞前端交付，但后端摘要白名单和 `error_message` 安全性仍需后端确认；
- 必须在部署了后端 `c1d923d`（或包含同等 W4 修正）的环境重新执行 E1/E2/E3/E5 接口级验证，重点复核：
  1. `POST /materials/{mid}/extract` 对 `extraction_failed` 返回 202/200；
  2. `POST/DELETE /materials/{mid}/links` 对 `verification_task` 返回 404，且 M08 trusted link 仍正常；
  3. 粘贴文本 `original_filename` 回显与 `paste.txt` 默认值；
  4. `GET /jobs?target_type=verification_task&target_id=...` 的返回结构、合同 Job 唯一性约束与 recheck 的 409 语义。

在完成上述真实后端复核前，准确表述为“前端契约修正已交付，待真实后端 W4 环境联调复验”。

## 7. 交付范围声明

本次只完成前端 `dev/frontend` 分支交付，不代表真实后端 W4 联调已经通过，也不代表已经合并到 `master`。
