# 模块开发说明书：M11 agent

> 上游依据：阶段二 §6.5、§7.4；阶段三 §5.0–§5.5、§6.2、§6.3、§8.1；阶段五 §3.11、§4.11、§6；阶段四 §3.10；契约 §2.11/§3.12；A5、A6。

## 1. 定位与职责边界

- **负责**：`agent_jobs` 统一任务表、原子领取、租约与超时回收、重试退避、三键幂等、Worker 进程、`LlmPort` 端口与 Pydantic AI 适配（`AgentGateway`）、4 个 P0 任务的 Prompt 与输出 Schema、`GET /jobs/*`。
- **不负责**：候选的落库与校验后的持久化（由各模块回调完成）；业务状态（本模块无业务写权限）。
- **绝对不**直接写业务表；只调度 + 调用各模块应用服务回调。

## 2. P0 功能与页面

无独立页面；任务态显示在 F10/F17/F21/F23/F25，对应 F-05 的异步执行、F-11/F-17/F-18 的 LLM 侧。

## 3. 数据对象与表

| 对象 | 表 | 要点 |
|---|---|---|
| AgentJob | `agent_jobs` | 六态；`task_type` 7 值；`attempt`/`max_attempts`（总执行 3 次语义）；`enqueue_key` UNIQUE(user_id,key)；`worker_id`/`lease_expires_at`；`prompt_version`/`model`/token/耗时 |

## 4. 本模块负责的 API

| ID | 端点 | 要点 |
|---|---|---|
| JOB-01 | `GET /jobs/{job_id}` | `{status, attempt, error_code, result_summary, replayed}`；前端轮询 |
| JOB-02 | `GET /jobs?target_type=&target_id=` | 目标相关任务列表 |

**对外服务**：`JobService.enqueue/claim/complete/fail/retryBackoff/reapExpired`、`AgentPipeline.run`、`LlmPort`。

## 5. 依赖与被依赖

- **依赖**：`shared`（端口：`LlmPort` 由应用层定义、本模块实现）、各模块回调接口（M04/M07/M08/M10）。
- **被依赖**：**无业务模块 import 本模块**；`admin` 读 `agent_jobs` 做监控。

## 6. 代码结构与分层（A1：**复杂模块，保留 domain.py**）

```
modules/agent/
  api.py         # JOB-01/02
  service.py     # JobService（入队/领取/完成/失败/重试/回收）
  domain.py      # 六态迁移规则、租约判据、重试分类
  repo.py        # agent_jobs（SKIP LOCKED 查询）
  schemas.py     # JobDTO / 各任务输出 Schema
  gateway.py     # LlmPort 实现：Pydantic AI v2（A6）
  pipeline.py    # AgentPipeline：按 task_type 分支
  prompts/       # extract_material.md 等，含 prompt_version
```

> `domain` 不得 import `pydantic_ai`；`gateway` 是唯一接触 SDK 的层。

## 7. 关键流程与状态

**7.1 领取**：`UPDATE … WHERE id = (SELECT id … WHERE status='queued' AND due_at<=now() OR (status='running' AND lease_expires_at<now() AND attempt<max)) FOR UPDATE SKIP LOCKED RETURNING *`；置 `running`＋`worker_id`＋租约 5 分钟＋`attempt+1`；每 60s 续租。

**7.2 执行（Pipeline）**
`dispatch(task_type)` → 组装 `AgentContext`（只读 DTO）→ `LlmPort` → L1 结构校验（失败修复重试一次）→ 回调模块 L2（证据定位）/L3（业务规则）→ 候选持久化 → **同事务** 置 `succeeded`。
任务**不包含** L4 用户确认；确认是独立同步业务事务。

**7.3 失败分类**
模型超时/429/5xx → 可重试；结构不符一次修复后仍失败 → `failed`；需人工 → `needs_manual`；目标已删除 → `cancelled`；达 `max_attempts` → `failed`。

**7.4 三键幂等**：`enqueue_key`（建任务唯一）／`dedupe_key`（来源证据，断言层）／`content_hash`（同轮内容）。

**7.5 P0 任务清单**

| task_type | 触发 | 本期 |
|---|---|---|
| `extract_material` | 上传可解析材料（自动） | ✅ |
| `extract_commitments` | 沟通新版本（自动） | ✅ |
| `organize_observation` | 用户点"整理观察"（手动） | ✅（可降级为手工建条目） |
| `extract_contract_items` | 发起核对（手动） | ✅（可后置，手工摘录兜底） |
| `cleanup_material_file` | 材料墓碑后（自动） | ✅（B1 保留） |
| `summarize_comparison` | 手动 | ⏸ P1 |
| `suggest_issues` | 手动 | ⏸ P1 |

## 8. 主要异常

| 场景 | 处理 |
|---|---|
| Worker 崩溃 | 租约到期由其他 Worker 接管 |
| 重复入队 | 返回既有 job（`replayed=true`） |
| 模型返回非 JSON/缺字段 | L1 修复重试 1 次 → `failed` |
| 摘录无法定位 | L2 拒收该候选，计 `rejected_count` |
| 目标在运行中被删 | 写入前检查 → `cancelled` |
| 清理文件失败达上限 | `needs_manual` + 告警，按 payload `storage_key` 人工清理 |
| 多 Worker 并发 | `SKIP LOCKED` 保证不重复 |

## 9. 与其他模块协作

1. **回调契约**：各模块提供 `on_extract_material_succeeded(job, candidates)` 之类入口；**签名需在第 3 天冻结**（与 M04 的 `ArchiveCommand` 同批）。
2. **入队键**：自动触发由本模块生成；手动触发由客户端 `Idempotency-Key` 派生。
3. **不持有业务 Session**：每次回调由模块开启自己的事务。
4. **与 M08**：M08 始终创建 task、10 行和 queued Job；合同检索后置只表示 Handler 暂不执行，Job 保持 queued，不由 M11 另建 task。Job 自动重试复用原 Job/task/snapshot。

## 10. 验收标准

- 双 Worker 并发，每个 job 恰好执行一次；杀进程后能被接管。
- 同 `enqueue_key` 重复入队不产生第二个 job。
- 重试 3 次后 `failed`/`needs_manual`，且**无任何业务写入**。
- 清理任务：墓碑后执行、文件缺失视为成功。
- Agent 输出不得出现 `confirmed` 状态或基线写入（跨模块断言）。

## 11. 设计依据

阶段二 §6.5/§7；阶段三 §5.0–§5.5/§6.2/§6.3/§8.1；阶段五 §3.11/§6；阶段四 §3.10；A5、A6；契约 §2.11、§3.12。
