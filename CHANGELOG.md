# Changelog

本文件自发布候选收口（2026-12-21）起记录 RentMate 的真实变更；此前实现历史见 Git 提交历史。格式不强制遵循特定规范，只记录可核实的变更与验证结果。

## [未发布] 1.0 发布候选（2026-12-21，分支 `release-1.0`）

- **基线提交**：`4bd755dbcf684020cbfe5c32b83523050051f75c`（`4bd755d`）
- **版本说明**：本条目对应 `release-1.0` 分支的发布候选；代码内版本声明仍为 `0.1.0`，正式发布版本号与 Git 标签待发布流程确认，本次收口未调整版本声明。

### 修复（Beta 后端修复，`a7288aef5ef6dfe7857838c2473af2869ad859dc`）

- **A-01 材料解析空白校验**：文本解析遇到纯空白内容返回 `parse_failed`（保留原件与失败状态），材料上下文与提取处理器对纯空白文本拒绝继续调用模型；补充空白/0 字节/正常文本的材料 API、服务与解析测试。
- **A-02 管理员脚本状态校验**：`backend/scripts/create_admin.py` 先拒绝非 `active` 用户，再判断是否已是管理员，避免禁用账号被误报为 `already_admin`；补充 active admin / disabled admin / disabled 普通用户用例。
- **A-03 上传接口 OpenAPI 请求体**：材料上传 POST 接口补充 multipart 文件与 JSON 粘贴两种请求体声明；新增运行时 OpenAPI 与静态 `API_OPENAPI_V1.yaml` 的对照测试。
- **测试基础设施**：`backend/tests/conftest.py` 将测试数据库校验从 `pytest_configure` 移至实际数据库测试的 setup 阶段；纯单元测试可在无 PostgreSQL 时运行，数据库测试仍对错误库名/不可达数据库 fail-closed 失败（不跳过）。

### 新增与整合（前端整合，`4bd755dbcf684020cbfe5c32b83523050051f75c`）

- 从前端 `dev/frontend@c36917b` 按路径整合管理员入口与认证跳转流程：
  - 登录/注册成功后合法站内 `redirect` 优先；无 `redirect` 时管理员默认进入 `/admin`，普通用户保持 `/plans`；
  - `AppShell` 仅对管理员显示“后台管理”入口；
  - 新增 `frontend/src/utils/post-auth.ts`（redirect 白名单校验与登录后目标解析）；
  - 新增 `frontend/src/utils/post-auth.spec.ts` 与 `frontend/src/components/AppShell.spec.ts`。
- 删除 7 个旧 M12 前端骨架重复文件（`frontend/src/api/admin.ts`、`api/auth.ts`、`api/http.ts`、`layouts/AdminLayout.vue`、`views/admin/AdminDemo.vue`、`AdminJobs.vue`、`AdminOverview.vue`），由现代 `api/client.ts`、`views/admin/AdminPage.vue` 等替代。
- 前端引入 Vitest 测试配置与依赖：`frontend/package.json` 新增 `test: vitest run` 及 `@vue/test-utils`、`jsdom`、`vitest`；`frontend/package-lock.json` 同步更新；`frontend/vite.config.ts` 配置 `test.environment = jsdom`。
- 旧的 Mock/真实混合模式、认证四接口成组校验、CSRF 双提交与错误处理行为保持不变；`mock/fixtures/claims_list.json` 未纳入本次前端整合修改。

### 测试与验证（2026-12-21）

- **后端全量测试**：从 `backend/` 目录执行 `.\.venv\Scripts\python.exe -m pytest tests -q -p no:cacheprovider`，目标数据库 `rentmate_test@0017_extract_job_active`，结果 **1071 passed, 0 failed, 0 skipped, 669 warnings**（232.16s，exit 0）。来源：`_review/Release/08_后端全量测试报告.md`。
  - 同一命令从仓库根目录执行会因测试使用相对路径读取 `alembic.ini`/`alembic/versions` 出现 6 个失败（1065 passed）；不是代码缺陷，后端测试应从 `backend/` 目录执行。
- **前端验证**：`npm ci` 成功；`npm run test` 通过 **2 个测试文件 / 11 个测试**（`post-auth.spec.ts` 8 + `AppShell.spec.ts` 3）；`vue-tsc --noEmit` 通过（exit 0）。来源：`_review/Release/05_前端整合验证报告.md`。

### 已知问题

- **Vite production build 未通过（环境问题，不是业务功能缺陷）**：`npm run build` 先执行 `vue-tsc --noEmit`（通过）再执行 `vite build`；Vite 转换 1881 个模块后在 `vite:esbuild-transpile` 删除临时文件时因 `Access is denied` 失败（exit 1）。已连续 3 次复验失败：默认 `%TEMP%`、进程级 `ESBUILD_BINARY_PATH`（同版本 0.28.2 本地二进制）、进程级 `TEMP`/`TMP` 重定向到可写目录均未解决。`frontend/dist/` 当前仅含 `favicon.svg`，无完整生产构建产物。**本发布候选不宣称 Vite production build 通过**，该问题需环境排查后补验。来源：`_review/Release/05_前端整合验证报告.md`、`06_Vite构建复验报告.md`、`07_Vite临时目录复验报告.md`。
- **依赖审计提示**：`npm ci` 报告 5 个 moderate 严重级别漏洞；未执行 `npm audit fix`，未为处理审计提示而升级依赖或修改 `package-lock.json`。
- **默认关闭项**：真实 LLM 调用（`LLM_ENABLED=false`）与 Worker 默认不启动；Agent 任务在未启用 Worker/LLM 时保持排队。后台演示数据重置路由仅存在于前端 Mock 模式，真实后端未实现。
