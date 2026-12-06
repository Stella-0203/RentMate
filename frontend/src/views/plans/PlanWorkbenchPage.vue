<script setup lang="ts">
/**
 * 计划工作台（D3-B2-2-1 骨架与数据展示；D3-B2-2-2 编辑计划 / 添加房源；
 * Day 1 内嵌 F08 需求管理 + 房源卡片进入 F11）
 *
 * 职责边界：
 *   - 三个区域（计划信息 / 需求摘要 / 房源列表）各自独立 loading、error、retry，
 *     任一区域失败不影响其余区域展示与重试；
 *   - 数据一律经 apiRequest 直取（route param planId + 页面取数），不引入 Store；
 *   - 需求与房源为分页接口，按 size=100 循环拉全量后再做前端统计（不假设首页含全部）；
 *   - 房源直接使用 GET 返回顺序（Mock 已按插入序逆序输出），前端不再反转；
 *   - 双层竞态保护：计划代次 planGeneration（planId 变化时递增，旧计划响应全部作废）
 *     + 区域独立请求序号（重试只作废本区域的在途请求）；写请求同样以代次校验结果；
 *   - 计划详情 404 为页面级错误（整页替换 + 返回列表入口），并跳过其余两区请求；
 *   - 编辑计划（PATCH，全字段可选，空串提交为 null）与添加房源（POST，name 必填）
 *     均以弹窗承载：脏检查后才弹放弃确认，成功后以接口返回/重新拉取的数据为准；
 *   - F08 需求管理为本页内嵌视图（showRequirements 切换，不新增路由）；返回时
 *     重新拉取需求摘要与计划计数；
 *   - 房源卡片整卡点击进入 /plans/:planId/properties/:pid；去比较仍为预留入口（D5）。
 */
import { computed, onBeforeUnmount, reactive, ref, watch } from "vue"
import { useRoute, useRouter } from "vue-router"
import { ElMessage, ElMessageBox } from "element-plus"
import type { FormInstance, FormRules } from "element-plus"
import { apiRequest, ApiClientError } from "../../api/client"
import AppShell from "../../components/AppShell.vue"
import StatusBadge from "../../components/StatusBadge.vue"
import ComparisonStartDialog from "../../components/property/ComparisonStartDialog.vue"
import RequirementsManager from "../../components/requirements/RequirementsManager.vue"
import { describeApiError } from "../../utils/errors"
import { fetchAllPages } from "../../utils/paging"
import { formatItemValue } from "../../utils/item-value"
import { PROPERTY_STATUS_TEXT } from "../../types/enums"
import type { Item, Issue, Plan, Property, PropertyStatus, Requirement } from "../../types/api"

const route = useRoute()
const router = useRouter()

/** 当前计划标识（路由参数；非字符串视为空，走页面级错误） */
const planId = computed(() => {
  const raw = route.params.planId
  return typeof raw === "string" ? raw : ""
})

/* ---------------------------------------------------------------------------
 * 区域状态（三区各自独立）
 * ------------------------------------------------------------------------- */

const plan = ref<Plan | null>(null)
const planLoading = ref(false)
const planError = ref<string | null>(null)
const planNotFound = ref(false)

const requirements = ref<Requirement[]>([])
const requirementsLoading = ref(false)
const requirementsError = ref<string | null>(null)

const properties = ref<Property[]>([])
const propertiesLoading = ref(false)
const propertiesError = ref<string | null>(null)

interface PropertySummary {
  loading: boolean
  error: boolean
  rent: string
  confirmed: number
  pending: number
  openIssues: number
}

const propertySummaries = ref<Record<string, PropertySummary>>({})
let summarySeq = 0

function propertySummary(propertyId: string): PropertySummary {
  return (
    propertySummaries.value[propertyId] ?? {
      loading: true,
      error: false,
      rent: "读取中",
      confirmed: 0,
      pending: 0,
      openIssues: 0,
    }
  )
}

/** 房源卡摘要：租金 + 已确认/待确认 + 未解决问题；失败不阻塞主列表 */
async function loadPropertySummaries(list: Property[]): Promise<void> {
  summarySeq += 1
  const seq = summarySeq
  const generation = planGeneration
  const initial: Record<string, PropertySummary> = {}
  for (const property of list) {
    initial[property.id] = {
      loading: true,
      error: false,
      rent: "读取中",
      confirmed: 0,
      pending: 0,
      openIssues: 0,
    }
  }
  propertySummaries.value = initial
  await Promise.all(
    list.map(async (property) => {
      try {
        const [items, issueResponse] = await Promise.all([
          fetchAllPages<Item>(
            `/properties/${property.id}/items`,
            () => generation === planGeneration && seq === summarySeq,
          ),
          apiRequest<{ items: Issue[] }>({ path: `/properties/${property.id}/issues` }),
        ])
        if (generation !== planGeneration || seq !== summarySeq) {
          return
        }
        const itemList = items ?? []
        const confirmedItems = itemList.filter((item) => item.confirm_status === "confirmed")
        const rentItem = itemList.find(
          (item) => item.item_code === "rent_amount" || item.name.includes("租金"),
        )
        const rent =
          rentItem === undefined
            ? "暂无租金信息"
            : rentItem.confirm_status === "confirmed"
              ? formatItemValue(rentItem)
              : "租金待确认"
        propertySummaries.value = {
          ...propertySummaries.value,
          [property.id]: {
            loading: false,
            error: false,
            rent,
            confirmed: confirmedItems.length,
            pending: itemList.filter((item) => item.confirm_status === "pending").length,
            openIssues: (issueResponse.body?.items ?? []).filter(
              (issue) => issue.status === "tracking",
            ).length,
          },
        }
      } catch {
        if (generation === planGeneration && seq === summarySeq) {
          propertySummaries.value = {
            ...propertySummaries.value,
            [property.id]: {
              loading: false,
              error: true,
              rent: "档案摘要暂不可用",
              confirmed: 0,
              pending: 0,
              openIssues: 0,
            },
          }
        }
      }
    }),
  )
}
/** F08 比较方案入口（创建 / 打开已有方案） */
const comparisonDialogOpen = ref(false)

/** F08 需求管理内嵌视图：true 时整页替换工作台主体，返回后刷新摘要 */
const showRequirements = ref(false)

/* ---------------------------------------------------------------------------
 * 双层竞态标识
 *   generation：计划代次——planId 变化/组件卸载时递增，旧计划的一切响应作废；
 *   各 seq：区域请求序号——该区域重试只递增自身，不废弃其他区域在途请求。
 * ------------------------------------------------------------------------- */

let planGeneration = 0
let planRequestSeq = 0
let requirementsRequestSeq = 0
let propertiesRequestSeq = 0
/** 需求/房源两区是否已发起过：计划 404 时两区跳过，重试计划成功后才补发 */
let sectionsStarted = false

function planRequestActive(generation: number, seq: number): boolean {
  return generation === planGeneration && seq === planRequestSeq
}

function requirementsRequestActive(generation: number, seq: number): boolean {
  return generation === planGeneration && seq === requirementsRequestSeq
}

function propertiesRequestActive(generation: number, seq: number): boolean {
  return generation === planGeneration && seq === propertiesRequestSeq
}

/* ---------------------------------------------------------------------------
 * 通用工具
 * ------------------------------------------------------------------------- */

function describeError(error: unknown): string {
  if (error instanceof ApiClientError) {
    if (error.kind === "network") {
      return "服务暂时不可用，请稍后重试"
    }
    return error.payload.message
  }
  if (error instanceof Error && error.message !== "") {
    return error.message
  }
  return "操作失败，请稍后重试"
}

/** 清空三区数据与状态（planId 切换时在发起新请求前调用） */
function resetAll(): void {
  plan.value = null
  planLoading.value = false
  planError.value = null
  planNotFound.value = false
  requirements.value = []
  requirementsLoading.value = false
  requirementsError.value = null
  properties.value = []
  propertiesLoading.value = false
  propertiesError.value = null
  propertySummaries.value = {}
  sectionsStarted = false
}

/* ---------------------------------------------------------------------------
 * 区域加载
 * ------------------------------------------------------------------------- */

async function loadPlan(): Promise<void> {
  planRequestSeq += 1
  const generation = planGeneration
  const seq = planRequestSeq
  planLoading.value = true
  planError.value = null
  planNotFound.value = false
  try {
    const response = await apiRequest<Plan>({ path: `/plans/${planId.value}` })
    if (!planRequestActive(generation, seq)) {
      return
    }
    if (response.body === null) {
      planError.value = "响应数据为空，请重试"
      return
    }
    // 浅拷贝后再入状态：Mock 返回的是内存库活引用（写入会原地修改同一对象），
    // 赋同一引用时 ref 判定未变化，computed（如 pageTitle）不会重算
    plan.value = { ...response.body }
  } catch (error) {
    if (!planRequestActive(generation, seq)) {
      return
    }
    if (error instanceof ApiClientError && error.kind === "http" && error.status === 404) {
      plan.value = null
      planNotFound.value = true
      return
    }
    planError.value = describeError(error)
  } finally {
    // 过期请求不得关闭新请求的 loading
    if (planRequestActive(generation, seq)) {
      planLoading.value = false
    }
  }
}

async function loadRequirements(): Promise<void> {
  requirementsRequestSeq += 1
  const generation = planGeneration
  const seq = requirementsRequestSeq
  requirementsLoading.value = true
  requirementsError.value = null
  try {
    const items = await fetchAllPages<Requirement>(
      `/plans/${planId.value}/requirements`,
      () => requirementsRequestActive(generation, seq),
    )
    if (items === null) {
      return
    }
    if (!requirementsRequestActive(generation, seq)) {
      return
    }
    // 元素浅拷贝：避免持有 Mock 内存库活引用（后续写入会静默改值而不触发渲染）
    requirements.value = items.map((item) => ({ ...item }))
  } catch (error) {
    if (!requirementsRequestActive(generation, seq)) {
      return
    }
    // 任一页失败：整块进入错误态，丢弃不完整数据
    requirements.value = []
    requirementsError.value = describeError(error)
  } finally {
    if (requirementsRequestActive(generation, seq)) {
      requirementsLoading.value = false
    }
  }
}

async function loadProperties(): Promise<void> {
  propertiesRequestSeq += 1
  const generation = planGeneration
  const seq = propertiesRequestSeq
  propertiesLoading.value = true
  propertiesError.value = null
  try {
    const items = await fetchAllPages<Property>(
      `/plans/${planId.value}/properties`,
      () => propertiesRequestActive(generation, seq),
    )
    if (items === null) {
      return
    }
    if (!propertiesRequestActive(generation, seq)) {
      return
    }
    // 元素浅拷贝：同上，切面与 Mock 内存库引用解耦
    properties.value = items.map((item) => ({ ...item }))
    void loadPropertySummaries(properties.value)
  } catch (error) {
    if (!propertiesRequestActive(generation, seq)) {
      return
    }
    properties.value = []
    propertiesError.value = describeError(error)
  } finally {
    if (propertiesRequestActive(generation, seq)) {
      propertiesLoading.value = false
    }
  }
}

/** 初次加载 / planId 变化：递增代次 → 清空旧数据 → 计划成功后再并行拉两区 */
async function loadAll(): Promise<void> {
  planGeneration += 1
  const generation = planGeneration
  resetAll()
  if (planId.value === "") {
    planNotFound.value = true
    return
  }
  await loadPlan()
  // 计划加载期间 planId 又变了：交由新的 loadAll 负责
  if (generation !== planGeneration) {
    return
  }
  // 404 为页面级错误：跳过其余两区请求
  if (planNotFound.value) {
    return
  }
  sectionsStarted = true
  void loadRequirements()
  void loadProperties()
}

/** 计划区重试：只刷新计划，不动两区；若此前 404 阻断了两区，成功后补发 */
async function retryPlan(): Promise<void> {
  if (planId.value === "") {
    return
  }
  const generation = planGeneration
  await loadPlan()
  if (generation !== planGeneration) {
    return
  }
  if (planNotFound.value || sectionsStarted) {
    return
  }
  sectionsStarted = true
  void loadRequirements()
  void loadProperties()
}

function retryRequirements(): void {
  void loadRequirements()
}

function retryProperties(): void {
  void loadProperties()
}

onBeforeUnmount(() => {
  // 卸载后丢弃所有在途响应
  planGeneration += 1
})

/* ---------------------------------------------------------------------------
 * 派生数据
 * ------------------------------------------------------------------------- */

const pageTitle = computed(() => plan.value?.name ?? "计划工作台")

const contextText = computed(() => {
  const current = plan.value
  if (current === null) {
    return ""
  }
  return [current.city, current.area]
    .filter((value): value is string => typeof value === "string" && value !== "")
    .join(" · ")
})

const hasPlanExtra = computed(() => {
  const current = plan.value
  if (current === null) {
    return false
  }
  return Boolean(current.city) || Boolean(current.area) || Boolean(current.note)
})

/** 生效中需求（GET 已排除 deleted，此处仅按 status 收窄） */
const activeRequirements = computed(() =>
  requirements.value.filter((requirement) => requirement.status === "active"),
)

const hardCount = computed(
  () => activeRequirements.value.filter((requirement) => requirement.kind === "hard").length,
)
const preferenceCount = computed(
  () => activeRequirements.value.filter((requirement) => requirement.kind === "preference").length,
)
const shelvedCount = computed(
  () => requirements.value.filter((requirement) => requirement.status === "shelved").length,
)
/** 按接口返回顺序取前三条 active 需求（暂搁不进入） */
const topRequirements = computed(() => activeRequirements.value.slice(0, 3))
const hasMoreActive = computed(() => activeRequirements.value.length > 3)
const hasAnyRequirement = computed(() => requirements.value.length > 0)

const propertyCount = computed(() => properties.value.length)
const propertyHeading = computed(() => {
  if (propertiesLoading.value || propertiesError.value !== null) {
    return "房源列表"
  }
  return `房源列表（${propertyCount.value}）`
})
const canCompare = computed(() => propertyCount.value >= 2)

/** 房源四态仅用于视觉语义，不改变状态含义 */
function propertyStatusTone(
  status: PropertyStatus,
): "neutral" | "brand" | "success" | "warning" {
  switch (status) {
    case "considering":
      return "brand"
    case "signed":
      return "success"
    case "abandoned":
      return "warning"
    default:
      return "neutral"
  }
}

/* ---------------------------------------------------------------------------
 * 表单：422 字段错误映射（复用 D2 计划列表页的处理模式，未抽公共模块）
 * ------------------------------------------------------------------------- */

/** 服务端 issue 码 → 中文提示（与 Mock 写路由 details 的 issue 取值对齐） */
const ISSUE_TEXTS: Record<string, string> = {
  required: "为必填项",
  type: "类型不正确",
  min_length: "长度不足",
  max_length: "长度超出限制",
}

const PLAN_FIELD_LABELS: Record<string, string> = {
  name: "计划名称",
  city: "城市",
  area: "区域",
  note: "备注",
}

const PROPERTY_FIELD_LABELS: Record<string, string> = {
  name: "房源名称",
  source_channel: "来源渠道",
  source_url: "来源链接",
}

function applyServerFieldErrors(
  details: unknown,
  target: Record<string, string>,
  labels: Record<string, string>,
): void {
  if (!Array.isArray(details)) {
    return
  }
  for (const item of details) {
    if (item === null || typeof item !== "object") {
      continue
    }
    const record = item as Record<string, unknown>
    const field = typeof record.field === "string" ? record.field : ""
    const issue = typeof record.issue === "string" ? record.issue : ""
    if (field === "" || issue === "") {
      continue
    }
    const issueText = ISSUE_TEXTS[issue] ?? "校验未通过"
    target[field] = `${labels[field] ?? field}${issueText}`
  }
}

function clearRecord(record: Record<string, string>): void {
  for (const key of Object.keys(record)) {
    delete record[key]
  }
}

/** 弹窗放弃确认（服务式 API；customStyle 约束宽度，375px 视口不溢出） */
async function confirmDiscard(message: string, title: string): Promise<boolean> {
  try {
    await ElMessageBox.confirm(message, title, {
      confirmButtonText: "放弃",
      cancelButtonText: "继续填写",
      type: "warning",
      customStyle: { maxWidth: "calc(100vw - 32px)" },
    })
    return true
  } catch {
    return false
  }
}

/* ---------------------------------------------------------------------------
 * 表单：编辑计划（PATCH /plans/{plan_id}；四字段全部提交，空串 → null 清空）
 * ------------------------------------------------------------------------- */

const editDialogVisible = ref(false)
const editFormRef = ref<FormInstance>()
const editForm = reactive({ name: "", city: "", area: "", note: "" })
/** 打开时的表单快照：与当前值比对判断"有未保存修改" */
const editBaseline = ref("")
const editSubmitting = ref(false)
const editError = ref<string | null>(null)
const editServerErrors = reactive<Record<string, string>>({})

const editRules: FormRules = {
  name: [
    { required: true, message: "请输入计划名称" },
    { max: 80, message: "计划名称不能超过 80 个字符" },
  ],
}

function openEditDialog(): void {
  // 两弹窗互斥：避免程序化调用绕过遮罩时叠加两份弹窗状态
  if (addDialogVisible.value) {
    return
  }
  const current = plan.value
  if (current === null) {
    return
  }
  editForm.name = current.name
  editForm.city = current.city ?? ""
  editForm.area = current.area ?? ""
  editForm.note = current.note ?? ""
  editBaseline.value = JSON.stringify(editForm)
  editError.value = null
  clearRecord(editServerErrors)
  editDialogVisible.value = true
}

function editDirty(): boolean {
  return JSON.stringify(editForm) !== editBaseline.value
}

/** 关闭（右上角 X / 遮罩 / ESC）与取消按钮共用：未修改直接关，有修改先确认 */
function closeEditDialogIfAllowed(done: () => void): void {
  if (editSubmitting.value) {
    return
  }
  if (!editDirty()) {
    done()
    return
  }
  void confirmDiscard("放弃本次修改？未保存的内容将丢失。", "放弃修改").then((discard) => {
    if (discard) {
      done()
    }
  })
}

function cancelEditDialog(): void {
  closeEditDialogIfAllowed(() => {
    editDialogVisible.value = false
  })
}

async function submitEdit(): Promise<void> {
  if (editSubmitting.value) {
    return
  }
  const form = editFormRef.value
  if (form === undefined) {
    return
  }
  try {
    await form.validate()
  } catch {
    return
  }
  clearRecord(editServerErrors)
  editError.value = null
  editSubmitting.value = true
  const generation = planGeneration
  try {
    const response = await apiRequest<Plan>({
      method: "PATCH",
      path: `/plans/${planId.value}`,
      body: {
        name: editForm.name,
        city: editForm.city === "" ? null : editForm.city,
        area: editForm.area === "" ? null : editForm.area,
        note: editForm.note === "" ? null : editForm.note,
      },
    })
    // 提交期间切换了计划：本次结果不写入新计划页面
    if (generation !== planGeneration) {
      return
    }
    if (response.body !== null) {
      // 浅拷贝：见 loadPlan 同处注释（Mock PATCH 返回内存库同一对象引用）
      plan.value = { ...response.body }
    }
    editDialogVisible.value = false
    ElMessage.success("计划信息已更新")
  } catch (error) {
    if (generation !== planGeneration) {
      return
    }
    if (error instanceof ApiClientError && error.kind === "http" && error.status === 422) {
      applyServerFieldErrors(error.payload.details, editServerErrors, PLAN_FIELD_LABELS)
      editError.value = error.payload.message
    } else {
      editError.value = describeError(error)
    }
  } finally {
    if (generation === planGeneration) {
      editSubmitting.value = false
    }
  }
}

/* ---------------------------------------------------------------------------
 * 表单：添加房源（POST /plans/{plan_id}/properties；name 必填，其余可空）
 * name 的 120 字上限属交互层 UX 约束（契约未设长度限制）。
 * ------------------------------------------------------------------------- */

const addDialogVisible = ref(false)
const addFormRef = ref<FormInstance>()
const addForm = reactive({ name: "", source_channel: "", source_url: "" })
const addBaseline = ref("")
const addSubmitting = ref(false)
const addError = ref<string | null>(null)
const addServerErrors = reactive<Record<string, string>>({})

const addRules: FormRules = {
  name: [
    { required: true, message: "请填写房源名称" },
    { max: 120, message: "房源名称不能超过 120 个字符" },
  ],
}

function openAddDialog(): void {
  // 两弹窗互斥：同上
  if (editDialogVisible.value) {
    return
  }
  // 每次打开都重新初始化，绝不带出上一次未保存内容
  addForm.name = ""
  addForm.source_channel = ""
  addForm.source_url = ""
  addBaseline.value = JSON.stringify(addForm)
  addError.value = null
  clearRecord(addServerErrors)
  addDialogVisible.value = true
}

function addDirty(): boolean {
  return JSON.stringify(addForm) !== addBaseline.value
}

function closeAddDialogIfAllowed(done: () => void): void {
  if (addSubmitting.value) {
    return
  }
  if (!addDirty()) {
    done()
    return
  }
  void confirmDiscard("放弃添加？本次填写的内容不会保存。", "放弃添加").then((discard) => {
    if (discard) {
      done()
    }
  })
}

function cancelAddDialog(): void {
  closeAddDialogIfAllowed(() => {
    addDialogVisible.value = false
  })
}

async function submitAdd(): Promise<void> {
  if (addSubmitting.value) {
    return
  }
  const form = addFormRef.value
  if (form === undefined) {
    return
  }
  try {
    await form.validate()
  } catch {
    return
  }
  clearRecord(addServerErrors)
  addError.value = null
  addSubmitting.value = true
  const generation = planGeneration
  try {
    await apiRequest<Property>({
      method: "POST",
      path: `/plans/${planId.value}/properties`,
      body: {
        name: addForm.name,
        source_channel: addForm.source_channel === "" ? null : addForm.source_channel,
        source_url: addForm.source_url === "" ? null : addForm.source_url,
      },
    })
    if (generation !== planGeneration) {
      return
    }
    addDialogVisible.value = false
    ElMessage.success("房源已添加")
    // 以服务端数据为准：复用既有竞态机制重取列表与计划计数，不伪造本地成功数据
    void loadProperties()
    void loadPlan()
  } catch (error) {
    if (generation !== planGeneration) {
      return
    }
    if (error instanceof ApiClientError && error.kind === "http" && error.status === 422) {
      applyServerFieldErrors(error.payload.details, addServerErrors, PROPERTY_FIELD_LABELS)
      addError.value = error.payload.message
    } else {
      addError.value = describeError(error)
    }
  } finally {
    if (generation === planGeneration) {
      addSubmitting.value = false
    }
  }
}

/* ---------------------------------------------------------------------------
 * F08 入口 / F11 跳转 / 预留入口
 * ------------------------------------------------------------------------- */

/** 进入 F08：计划已加载才可进入；关闭其他弹窗，避免叠加 */
function openRequirements(): void {
  if (plan.value === null) {
    return
  }
  editDialogVisible.value = false
  addDialogVisible.value = false
  showRequirements.value = true
  if (typeof window !== "undefined") {
    window.scrollTo({ top: 0 })
  }
}

/** 返回 F06：重新读取需求摘要与计划计数（F08 内可能增改删暂搁） */
function closeRequirements(): void {
  showRequirements.value = false
  void loadRequirements()
  void loadPlan()
}

/** 房源卡片整卡进入 F11（路由同时携带 planId 与 pid） */
function openProperty(propertyId: string): void {
  void router.push(`/plans/${planId.value}/properties/${propertyId}`)
}

/**
 * 去比较：打开比较方案入口（GET 列表 + POST 创建由子组件完成）。
 * 创建后进入 ComparisonPage 编辑维度、增删房源并生成快照。
 */
function handleCompare(): void {
  if (!canCompare.value) {
    return
  }
  comparisonDialogOpen.value = true
}

function openComparison(comparisonId: string): void {
  comparisonDialogOpen.value = false
  void router.push(`/plans/${planId.value}/comparisons/${comparisonId}`)
}

function goBackToList(): void {
  void router.push("/plans")
}

/* ---------------------------------------------------------------------------
 * 入口监听：必须置于所有依赖声明之后
 * （immediate 回调在 setup 期间同步执行，若监听器声明在弹窗状态之前，
 *   回调访问其后的 const 会落入暂时性死区并抛 ReferenceError）
 * ------------------------------------------------------------------------- */

watch(
  planId,
  () => {
    // 换计划：退出需求管理、关闭并复位两个弹窗，旧计划未保存内容不带入新计划
    showRequirements.value = false
    editDialogVisible.value = false
    addDialogVisible.value = false
    comparisonDialogOpen.value = false
    editSubmitting.value = false
    addSubmitting.value = false
    void loadAll()
  },
  { immediate: true },
)
</script>

<template>
  <AppShell
    :title="showRequirements ? '需求' : pageTitle"
    :back-to="showRequirements ? undefined : '/plans'"
  >
    <template #context>
      <p v-if="showRequirements && plan !== null" class="page-subtitle">
        所属计划：{{ plan.name }}
      </p>
      <p v-else-if="contextText !== ''" class="page-subtitle">{{ contextText }}</p>
    </template>

    <!-- F08：计划工作台内嵌需求管理（不新增路由；返回时刷新摘要） -->
    <RequirementsManager
      v-if="showRequirements && !planNotFound"
      :plan-id="planId"
      :plan-name="plan?.name ?? ''"
      @back="closeRequirements"
    />

    <!-- 计划详情 404：页面级错误，整页替换主体，保留顶栏返回入口 -->
    <div v-else-if="planNotFound" class="page-error">
      <p class="page-error-title">计划不存在或已删除</p>
      <p class="page-error-hint">该计划可能已被删除，或链接地址有误。</p>
      <el-button type="primary" class="rm-brand-btn" @click="goBackToList">返回计划列表</el-button>
    </div>

    <div v-else class="workbench">
      <!-- 1. 计划信息区 -->
      <section class="wb-card" aria-label="计划信息">
        <header class="wb-card-head">
          <h2 class="wb-card-title">计划信息</h2>
          <el-button size="small" @click="openEditDialog">编辑计划</el-button>
        </header>

        <p v-if="planLoading && plan === null" class="hint">正在加载计划信息…</p>

        <el-alert
          v-else-if="planError !== null"
          type="error"
          :title="planError"
          :closable="false"
          show-icon
        >
          <div class="state-actions">
            <span>计划信息加载失败，可点击重试。</span>
            <el-button size="small" :loading="planLoading" @click="retryPlan">重试</el-button>
          </div>
        </el-alert>

        <div v-else-if="plan !== null" class="wb-card-body">
          <div class="plan-head">
            <h3 class="plan-name">{{ plan.name }}</h3>
            <StatusBadge v-if="plan.is_demo" text="演示" tone="neutral" />
          </div>
          <ul v-if="hasPlanExtra" class="info-list">
            <li v-if="plan.city" class="info-row">
              <span class="info-label">城市</span>
              <span class="info-value">{{ plan.city }}</span>
            </li>
            <li v-if="plan.area" class="info-row">
              <span class="info-label">区域</span>
              <span class="info-value">{{ plan.area }}</span>
            </li>
            <li v-if="plan.note" class="info-row">
              <span class="info-label">备注</span>
              <span class="info-value">{{ plan.note }}</span>
            </li>
          </ul>
          <p v-else class="hint">暂无更多计划信息</p>
        </div>
      </section>

      <!-- 2/3. 需求摘要 + 房源列表（桌面两列，≤768px 单列） -->
      <div class="workbench-grid">
        <section class="wb-card" aria-label="需求摘要">
          <header class="wb-card-head">
            <h2 class="wb-card-title">需求摘要</h2>
            <el-button size="small" @click="openRequirements">管理需求</el-button>
          </header>

          <p v-if="requirementsLoading" class="hint">正在加载需求…</p>

          <el-alert
            v-else-if="requirementsError !== null"
            type="error"
            :title="requirementsError"
            :closable="false"
            show-icon
          >
            <div class="state-actions">
              <span>需求摘要加载失败，可点击重试。</span>
              <el-button size="small" :loading="requirementsLoading" @click="retryRequirements">
                重试
              </el-button>
            </div>
          </el-alert>

          <div v-else class="wb-card-body">
            <p v-if="!hasAnyRequirement" class="hint">
              还没有需求。没有需求也可以添加房源；比较时只展示房源信息，不做是否符合的判断。
            </p>
            <template v-else>
              <div class="req-counts">
                <span class="req-count"><strong>{{ hardCount }}</strong> 硬性条件</span>
                <span class="req-count"><strong>{{ preferenceCount }}</strong> 偏好</span>
                <span class="req-count"><strong>{{ shelvedCount }}</strong> 暂搁</span>
              </div>
              <ul v-if="topRequirements.length > 0" class="req-names">
                <li v-for="requirement in topRequirements" :key="requirement.id" class="req-name">
                  {{ requirement.name }}
                </li>
              </ul>
              <p v-if="hasMoreActive" class="hint">还有其余需求</p>
            </template>
          </div>
        </section>

        <section class="wb-card" aria-label="房源列表">
          <header class="wb-card-head">
            <h2 class="wb-card-title">{{ propertyHeading }}</h2>
            <div class="head-actions">
              <el-button size="small" type="primary" class="rm-brand-btn" @click="openAddDialog">
                添加房源
              </el-button>
              <el-button
                size="small"
                :disabled="!canCompare"
                @click="handleCompare"
              >
                去比较
              </el-button>
            </div>
          </header>

          <p v-if="!canCompare && !propertiesLoading && propertiesError === null" class="hint">
            至少添加两套房源后才能比较。
          </p>

          <p v-if="propertiesLoading" class="hint">正在加载房源…</p>

          <el-alert
            v-else-if="propertiesError !== null"
            type="error"
            :title="propertiesError"
            :closable="false"
            show-icon
          >
            <div class="state-actions">
              <span>房源列表加载失败，可点击重试。</span>
              <el-button size="small" :loading="propertiesLoading" @click="retryProperties">
                重试
              </el-button>
            </div>
          </el-alert>

          <div v-else class="wb-card-body">
            <p v-if="properties.length === 0" class="hint">还没有房源。</p>
            <ul v-else class="property-list">
              <li
                v-for="item in properties"
                :key="item.id"
                class="property-card property-card-clickable"
                :class="{ 'property-card-muted': item.status === 'abandoned' || item.status === 'signed' }"
                role="button"
                tabindex="0"
                @click="openProperty(item.id)"
                @keydown.enter="openProperty(item.id)"
                @keydown.space.prevent="openProperty(item.id)"
              >
                <div class="property-head">
                  <span class="property-name">{{ item.name }}</span>
                  <StatusBadge
                    :text="PROPERTY_STATUS_TEXT[item.status]"
                    :tone="propertyStatusTone(item.status)"
                  />
                </div>
                <p v-if="item.source_channel" class="property-source">
                  来源：{{ item.source_channel }}
                </p>

                <div v-if="propertySummary(item.id).loading" class="property-summary-hint">
                  正在读取档案摘要…
                </div>
                <div v-else-if="propertySummary(item.id).error" class="property-summary-hint">
                  档案摘要暂不可用，点进房源仍可正常查看。
                </div>
                <div v-else class="property-summary">
                  <span class="property-summary-item">租金：{{ propertySummary(item.id).rent }}</span>
                  <span class="property-summary-item">
                    已确认 {{ propertySummary(item.id).confirmed }}
                  </span>
                  <span class="property-summary-item">
                    待确认 {{ propertySummary(item.id).pending }}
                  </span>
                  <span
                    v-if="propertySummary(item.id).openIssues > 0"
                    class="property-summary-issue"
                  >
                    未解决问题 {{ propertySummary(item.id).openIssues }}
                  </span>
                </div>

                <p v-if="item.status === 'abandoned'" class="property-note">
                  已放弃，默认不进入新的比较；仍可进入查看历史信息。
                </p>
                <p v-else-if="item.status === 'signed'" class="property-note">
                  已签约，默认不进入新的比较。
                </p>
              </li>
            </ul>
          </div>
        </section>
      </div>
    </div>

    <!-- 编辑计划：PATCH /plans/{planId}，四字段全部可选，空串按 null 提交（显式清空） -->
    <el-dialog
      v-model="editDialogVisible"
      title="编辑计划信息"
      :width="'min(92vw, 480px)'"
      :top="'6vh'"
      :before-close="closeEditDialogIfAllowed"
      class="workbench-dialog"
    >
      <el-alert v-if="editError" type="error" :title="editError" show-icon class="form-alert" />
      <p class="form-context">只改你想更新的内容；留空并保存会清空对应字段。</p>
      <el-form ref="editFormRef" :model="editForm" :rules="editRules" label-position="top">
        <el-form-item label="计划名称（必填）" prop="name" :error="editServerErrors.name" required>
          <el-input
            v-model.trim="editForm.name"
            maxlength="80"
            show-word-limit
            placeholder="例如：深圳南山租房 2026"
          />
        </el-form-item>
        <el-form-item label="城市（选填）" prop="city" :error="editServerErrors.city">
          <el-input v-model.trim="editForm.city" placeholder="例如：深圳" />
        </el-form-item>
        <el-form-item label="目标区域（选填）" prop="area" :error="editServerErrors.area">
          <el-input v-model.trim="editForm.area" placeholder="例如：南山区" />
        </el-form-item>
        <el-form-item label="补充说明（选填）" prop="note" :error="editServerErrors.note">
          <el-input
            v-model.trim="editForm.note"
            type="textarea"
            :rows="2"
            placeholder="例如：预算 8000/月，科技园通勤 30 分钟内"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button :disabled="editSubmitting" @click="cancelEditDialog">取消</el-button>
        <el-button type="primary" :loading="editSubmitting" @click="submitEdit">保存</el-button>
      </template>
    </el-dialog>

    <!-- 添加房源：POST /plans/{planId}/properties，name 必填，来源信息可空 -->
    <el-dialog
      v-model="addDialogVisible"
      title="添加房源"
      :width="'min(92vw, 480px)'"
      :top="'6vh'"
      :before-close="closeAddDialogIfAllowed"
      class="workbench-dialog"
    >
      <el-alert v-if="addError" type="error" :title="addError" show-icon class="form-alert" />
      <p v-if="plan !== null" class="form-context">所属计划：{{ plan.name }}</p>
      <p class="form-context">添加后可以继续上传房源截图、聊天记录，或记录看房情况。</p>
      <el-form ref="addFormRef" :model="addForm" :rules="addRules" label-position="top">
        <el-form-item label="房源名称（必填）" prop="name" :error="addServerErrors.name" required>
          <el-input
            v-model.trim="addForm.name"
            maxlength="120"
            show-word-limit
            placeholder="例如：海岸城·天利中央广场 两房"
          />
        </el-form-item>
        <el-form-item label="来源渠道（选填）" prop="source_channel" :error="addServerErrors.source_channel">
          <el-select
            v-model="addForm.source_channel"
            class="full-select"
            filterable
            allow-create
            clearable
            placeholder="选择或输入来源，例如贝壳找房、链家、朋友推荐"
          >
            <el-option
              v-for="channel in ['贝壳找房', '链家', '安居客', '58 同城', '小红书', '朋友推荐', '其他']"
              :key="channel"
              :label="channel"
              :value="channel"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="来源链接（选填）" prop="source_url" :error="addServerErrors.source_url">
          <el-input v-model.trim="addForm.source_url" placeholder="例如：房源详情页链接" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button :disabled="addSubmitting" @click="cancelAddDialog">取消</el-button>
        <el-button type="primary" :loading="addSubmitting" @click="submitAdd">添加</el-button>
      </template>
    </el-dialog>

    <ComparisonStartDialog
      :open="comparisonDialogOpen"
      :plan-id="planId"
      @close="comparisonDialogOpen = false"
      @open="openComparison"
    />
  </AppShell>
</template>

<style scoped>
/* 页面骨架（限宽/padding/页头）由 AppShell 提供，页面自身不再包容器 */
.page-subtitle {
  margin: 0;
}

.workbench {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.wb-card {
  background: var(--rm-surface);
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius-lg);
  padding: 18px;
  box-shadow: var(--rm-shadow-card);
}

.wb-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 14px;
}

.wb-card-title {
  margin: 0;
  color: var(--rm-text-strong);
  font-size: 15px;
  font-weight: 700;
}

.wb-card-body {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.head-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.state-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.hint {
  margin: 0;
  color: var(--rm-text-secondary);
  font-size: 12.5px;
  line-height: 1.6;
}

/* 计划信息 */
.plan-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.plan-name {
  margin: 0;
  color: var(--rm-text-strong);
  font-size: 18px;
  font-weight: 700;
  word-break: break-all;
}

.info-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.info-row {
  display: flex;
  gap: 8px;
  font-size: 13px;
  line-height: 1.6;
}

.info-label {
  flex-shrink: 0;
  width: 40px;
  color: var(--rm-text-secondary);
}

.info-value {
  color: var(--rm-text);
  word-break: break-all;
}

/* 需求摘要 */
.req-counts {
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
}

.req-count {
  font-size: 13px;
  color: var(--rm-text);
}

.req-count strong {
  font-size: 16px;
  font-weight: 700;
  margin-right: 2px;
}

.req-names {
  margin: 0;
  padding-left: 18px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.req-name {
  font-size: 13px;
  color: var(--rm-text);
  word-break: break-all;
}

/* 房源列表 */
.property-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.property-card {
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius-lg);
  padding: 14px;
  background: var(--rm-surface);
}

/* 整卡进入 F11：轻量 hover/focus 反馈 */
.property-card-clickable {
  cursor: pointer;
  transition: box-shadow 0.15s ease, border-color 0.15s ease;
}

.property-card-clickable:hover {
  border-color: var(--rm-primary-border);
  box-shadow: var(--rm-shadow-hover);
}

.property-card-clickable:focus-visible {
  outline: 2px solid var(--rm-primary);
  outline-offset: 2px;
}

.property-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.property-name {
  color: var(--rm-text-strong);
  font-size: 13.5px;
  font-weight: 650;
  word-break: break-all;
}

.property-source {
  margin: 6px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  overflow-wrap: anywhere;
}

.property-note {
  margin: 6px 0 0;
  font-size: 12px;
  color: var(--rm-text-muted);
}

.property-summary {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 12px;
  margin-top: 8px;
  font-size: 11.5px;
  color: var(--rm-text-secondary);
}

.property-summary-item {
  white-space: nowrap;
}

.property-summary-issue {
  color: var(--rm-warning);
  font-weight: 600;
}

.property-summary-hint {
  margin-top: 8px;
  font-size: 11.5px;
  color: var(--rm-text-muted);
}

.property-card-muted {
  opacity: 0.72;
  background: var(--rm-surface-subtle);
}

/* 弹窗内元素（编辑计划 / 添加房源） */
.form-alert {
  margin-bottom: 16px;
}

.full-select {
  width: 100%;
}

.form-context {
  margin: 0 0 12px;
  font-size: 12px;
  color: var(--rm-text-secondary);
  overflow-wrap: anywhere;
}

/* 页面级错误（计划 404） */
.page-error {
  padding: 48px 16px;
  text-align: center;
}

.page-error-title {
  margin: 0 0 8px;
  font-size: 18px;
  font-weight: 600;
  color: var(--rm-text-strong);
}

.page-error-hint {
  margin: 0 0 16px;
  font-size: 13px;
  color: var(--rm-text-secondary);
}

/* 响应式：≤768px 单列；769–1200px 需求窄列 + 房源自适应；>1200px 同一两列在
   AppShell 892px 容器内微调留白（AppShell 限宽保持不变） */
.workbench-grid {
  display: grid;
  grid-template-columns: 1fr;
  gap: 16px;
  align-items: start;
}

@media (min-width: 900px) {
  .workbench-grid {
    grid-template-columns: 300px minmax(0, 1fr);
  }
}

@media (min-width: 1201px) {
  .workbench-grid {
    grid-template-columns: 320px minmax(0, 1fr);
    gap: 20px;
  }
}

/* 窄屏触控：卡片头按钮抬高点击区域（视觉尺寸保持 small） */
@media (max-width: 768px) {
  .wb-card-head .el-button {
    min-height: 32px;
  }
}
</style>
