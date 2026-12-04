<script setup lang="ts">
/**
 * F09 比较方案 / F10 比较结果（同一路由的两个只读阶段）
 *
 * 正式定义：F09 决定比哪些房、按哪些维度比并生成；F10 展示不可变快照，
 * 过期只标记 stale，不改快照，来源复用 F15。
 *
 * 当前外部状态（2026-12-02 计划 §5）：M10 比较模块未实现，比较方案创建、
 * 维度编辑、房源增删、生成快照与摘要均暂缓。Mock 仅从既有 comparison_result
 * 快照反推方案元数据；本页因此只做只读展示：
 *   - 不提供创建、编辑、加入/移除房源、生成、摘要按钮；
 *   - 不根据缺失信息推断匹配结论，只渲染 `info_status` / `match_status`；
 *   - `stale` 与原因只渲染接口字段，不自行计算过期。
 */
import { computed, ref, watch } from "vue"
import { useRoute, useRouter } from "vue-router"
import { ElMessage } from "element-plus"
import { apiRequest } from "../../api/client"
import { describeApiError, isNotFoundError } from "../../utils/errors"
import AppShell from "../../components/AppShell.vue"
import EmptyState from "../../components/EmptyState.vue"
import ErrorState from "../../components/ErrorState.vue"
import PageError from "../../components/PageError.vue"
import StatusBadge from "../../components/StatusBadge.vue"
import ItemSourceDrawer from "../../components/property/ItemSourceDrawer.vue"
import {
  COMPARISON_DIMENSION_SOURCE_TEXT,
  COMPARISON_INFO_STATUS_TEXT,
  COMPARISON_MATCH_STATUS_TEXT,
  PROPERTY_STATUS_TEXT,
} from "../../types/enums"
import {
  STALE_REASON_TEXT,
  comparisonInfoTone,
  comparisonMatchTone,
} from "../../utils/comparisons"
import type {
  ComparisonDimension,
  ComparisonPlan,
  ItemDetail,
  Plan,
  Property,
  Result,
  ResultCell,
  ResultRow,
  StaleReason,
} from "../../types/api"

const route = useRoute()
const router = useRouter()

const planId = computed(() => {
  const raw = route.params.planId
  return typeof raw === "string" ? raw : ""
})

const comparisonId = computed(() => {
  const raw = route.params.cid
  return typeof raw === "string" ? raw : ""
})

const resultId = computed(() => {
  const raw = route.query.result
  return typeof raw === "string" && raw !== "" ? raw : null
})

const plan = ref<Plan | null>(null)
const comparison = ref<ComparisonPlan | null>(null)
const properties = ref<Property[]>([])
const results = ref<{ id: string; created_at: string; stale: boolean }[]>([])
const result = ref<Result | null>(null)

const loading = ref(false)
const error = ref<string | null>(null)
const notFoundKind = ref<"plan" | "comparison" | "result" | null>(null)

const sourceItem = ref<ItemDetail | null>(null)
const sourcePid = ref("")
const sourceLoadingId = ref<string | null>(null)

let requestSeq = 0

const pageTitle = computed(() => (result.value === null ? "比较方案" : "比较结果"))
const backTo = computed(() => `/plans/${planId.value}`)

function formatDateTime(iso: string | undefined): string {
  if (iso === undefined || iso === "") {
    return "—"
  }
  return iso.replace("T", " ").slice(0, 16)
}

function staleReasonText(reason: StaleReason): string {
  return STALE_REASON_TEXT[reason] ?? "输入已变化"
}

function sortedDimensions(): ComparisonDimension[] {
  const dimensions = comparison.value?.dimensions ?? []
  return [...dimensions].sort((left, right) => left.sort_order - right.sort_order)
}

interface DisplayColumn {
  property_id: string
  property_name: string
}

interface DisplayCell {
  column: DisplayColumn
  cell: ResultCell | undefined
}

interface DisplayRow {
  dimension: ComparisonDimension
  cells: DisplayCell[]
}

const displayColumns = computed<DisplayColumn[]>(() =>
  (result.value?.columns ?? []).map((column) => ({
    property_id: column.property_id ?? "",
    property_name: column.property_name?.trim() || "未命名房源",
  })),
)

const displayRows = computed<DisplayRow[]>(() => {
  const rows = result.value?.rows ?? []
  return rows.map((row) => ({
    dimension: row.dimension,
    cells: displayColumns.value.map((column) => ({
      column,
      cell: cellFor(row, column.property_id),
    })),
  }))
})

const displayCards = computed(() =>
  displayColumns.value.map((column) => ({
    column,
    rows: displayRows.value.map((row) => ({
      dimension: row.dimension,
      cell: row.cells.find((entry) => entry.column.property_id === column.property_id)?.cell,
    })),
  })),
)

function propertyById(id: string): Property | undefined {
  return properties.value.find((property) => property.id === id)
}

function propertyName(id: string): string {
  return propertyById(id)?.name ?? `房源 ${id.slice(0, 8)}`
}

function cellFor(row: ResultRow, propertyId: string): ResultCell | undefined {
  return row.cells.find((cell) => cell.property_id === propertyId)
}

function cellValue(cell: ResultCell | undefined): string {
  const display = cell?.value_display?.trim() ?? ""
  return display === "" ? "—" : display
}

function cellIsMuted(cell: ResultCell): boolean {
  return cell.info_status === "no_info" || cell.info_status === "not_applicable"
}

async function loadProperties(ids: string[]): Promise<void> {
  const loaded = await Promise.all(
    ids.map(async (id) => {
      try {
        const response = await apiRequest<Property>({ path: `/properties/${id}` })
        return response.body ?? undefined
      } catch {
        return undefined
      }
    }),
  )
  properties.value = loaded.filter((property): property is Property => property !== undefined)
}

async function loadResult(id: string): Promise<void> {
  const response = await apiRequest<Result>({ path: `/results/${id}` })
  if (response.body === null) {
    throw new Error("比较结果响应为空")
  }
  if (response.body.comparison_id !== comparisonId.value) {
    notFoundKind.value = "result"
    result.value = null
    return
  }
  result.value = response.body
}

async function loadPage(): Promise<void> {
  requestSeq += 1
  const seq = requestSeq
  loading.value = true
  error.value = null
  notFoundKind.value = null
  plan.value = null
  comparison.value = null
  properties.value = []
  results.value = []
  result.value = null
  sourceItem.value = null

  if (planId.value === "" || comparisonId.value === "") {
    notFoundKind.value = "comparison"
    loading.value = false
    return
  }

  try {
    const planResponse = await apiRequest<Plan>({ path: `/plans/${planId.value}` })
    if (seq !== requestSeq) {
      return
    }
    if (planResponse.body === null) {
      error.value = "计划响应为空，请重试"
      return
    }
    plan.value = planResponse.body

    const comparisonResponse = await apiRequest<ComparisonPlan>({
      path: `/comparisons/${comparisonId.value}`,
    })
    if (seq !== requestSeq) {
      return
    }
    if (comparisonResponse.body === null) {
      error.value = "比较方案响应为空，请重试"
      return
    }
    if (comparisonResponse.body.plan_id !== planId.value) {
      notFoundKind.value = "comparison"
      return
    }
    comparison.value = comparisonResponse.body

    await loadProperties(comparisonResponse.body.property_ids)
    if (seq !== requestSeq) {
      return
    }

    const resultsResponse = await apiRequest<{
      items: { id: string; created_at: string; stale: boolean }[]
    }>({ path: `/comparisons/${comparisonId.value}/results` })
    if (seq !== requestSeq) {
      return
    }
    if (resultsResponse.body === null) {
      error.value = "比较结果列表响应为空，请重试"
      return
    }
    results.value = resultsResponse.body.items

    if (resultId.value !== null) {
      await loadResult(resultId.value)
    }
  } catch (err) {
    if (seq !== requestSeq) {
      return
    }
    if (isNotFoundError(err)) {
      notFoundKind.value =
        plan.value === null ? "plan" : resultId.value !== null ? "result" : "comparison"
      return
    }
    error.value = describeApiError(err)
  } finally {
    if (seq === requestSeq) {
      loading.value = false
    }
  }
}

function openResult(id: string): void {
  void router.push({ query: { ...route.query, result: id } })
}

function closeResult(): void {
  const query = { ...route.query }
  delete query.result
  void router.push({ query })
}

async function openSource(cell: ResultCell): Promise<void> {
  const itemId = cell.source_item_id
  if (itemId === undefined || itemId === null || itemId === "") {
    return
  }
  if (sourceLoadingId.value !== null) {
    return
  }
  sourceLoadingId.value = itemId
  try {
    const response = await apiRequest<ItemDetail>({ path: `/items/${itemId}` })
    if (response.body === null) {
      ElMessage.error("信息项详情为空，请重试")
      return
    }
    sourcePid.value = cell.property_id
    sourceItem.value = response.body
  } catch (err) {
    ElMessage.error(isNotFoundError(err) ? "来源信息项不存在或不可访问" : describeApiError(err))
  } finally {
    sourceLoadingId.value = null
  }
}

function retry(): void {
  void loadPage()
}

watch(
  () => [planId.value, comparisonId.value, resultId.value],
  () => {
    void loadPage()
  },
  { immediate: true },
)
</script>

<template>
  <AppShell :title="pageTitle" :back-to="backTo">
    <p v-if="loading" class="state-loading">正在加载比较数据…</p>

    <PageError
      v-else-if="notFoundKind === 'plan'"
      title="计划不存在或不可访问"
      hint="请返回计划列表重新选择。"
    >
      <el-button type="primary" class="rm-brand-btn" @click="router.push('/plans')">
        返回计划列表
      </el-button>
    </PageError>

    <PageError
      v-else-if="notFoundKind === 'comparison'"
      title="比较方案不存在或不可访问"
      hint="当前地址没有可展示的比较方案；比较方案创建与生成暂缓（M10）。"
    >
      <el-button type="primary" class="rm-brand-btn" @click="router.push(backTo)">
        返回计划工作台
      </el-button>
    </PageError>

    <PageError
      v-else-if="notFoundKind === 'result'"
      title="比较结果不存在或不属于当前方案"
      hint="结果快照不可跨方案读取，请返回方案后重新选择。"
    >
      <el-button type="primary" class="rm-brand-btn" @click="closeResult">
        返回比较方案
      </el-button>
    </PageError>

    <PageError v-else-if="error !== null" title="比较数据加载失败" :hint="error">
      <el-button type="primary" class="rm-brand-btn" :loading="loading" @click="retry">
        重试
      </el-button>
      <el-button @click="router.push(backTo)">返回计划工作台</el-button>
    </PageError>

    <template v-else-if="plan !== null && comparison !== null">
      <!-- F10 结果态 -->
      <template v-if="resultId !== null">
        <ErrorState
          v-if="result === null"
          message="比较结果不存在或不属于当前方案"
          hint="结果快照不可跨方案读取。"
          @retry="retry"
        />

        <template v-else>
          <section class="rm-panel result-head" aria-label="比较结果信息">
            <div class="result-head-main">
              <div class="result-title-row">
                <h1 class="result-title">快照详情</h1>
                <StatusBadge
                  :text="result.stale ? '可能过期' : '快照有效'"
                  :tone="result.stale ? 'warning' : 'success'"
                />
              </div>
              <p class="result-meta">
                所属计划：{{ plan.name }} · 方案：{{ comparison.name }} · 生成于
                {{ formatDateTime(result.created_at) }}
              </p>
            </div>
            <div class="result-head-actions">
              <el-button size="small" @click="closeResult">返回方案</el-button>
            </div>
          </section>

          <el-alert
            v-if="result.stale"
            type="warning"
            :closable="false"
            show-icon
            class="stale-alert"
            title="该结果可能已过期"
          >
            <p class="stale-reasons">
              原因：{{ (result.stale_reason ?? []).map(staleReasonText).join("、") || "输入已变化" }}。
              快照内容不会被修改，也不会自动重算。
            </p>
          </el-alert>

          <section class="rm-panel result-summary" aria-label="结果摘要">
            <span>参与房源 {{ result.columns.length }} 套</span>
            <span>比较维度 {{ result.rows.length }} 项</span>
            <span v-if="result.open_issue_count !== undefined">
              未处理问题 {{ result.open_issue_count }} 个（仅参考）
            </span>
          </section>

          <!-- 桌面矩阵 -->
          <section class="rm-panel comparison-table-wrap" aria-label="比较矩阵">
            <table class="comparison-table">
              <thead>
                <tr>
                  <th scope="col">维度</th>
                  <th v-for="column in displayColumns" :key="column.property_id" scope="col">
                    {{ column.property_name }}
                  </th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in displayRows" :key="row.dimension.sort_order">
                  <th scope="row" class="dimension-cell">
                    <span class="dimension-name">{{ row.dimension.name }}</span>
                    <span class="dimension-meta">
                      {{ COMPARISON_DIMENSION_SOURCE_TEXT[row.dimension.source] }}
                      <template v-if="row.dimension.note"> · {{ row.dimension.note }}</template>
                    </span>
                  </th>
                  <td
                    v-for="entry in row.cells"
                    :key="`${row.dimension.sort_order}-${entry.column.property_id}`"
                    class="value-cell"
                  >
                    <template v-if="entry.cell !== undefined">
                      <div class="cell-value" :class="{ 'cell-muted': cellIsMuted(entry.cell) }">
                        {{ cellValue(entry.cell) }}
                      </div>
                      <div class="cell-badges">
                        <StatusBadge
                          :text="COMPARISON_INFO_STATUS_TEXT[entry.cell.info_status]"
                          :tone="comparisonInfoTone(entry.cell.info_status)"
                        />
                        <StatusBadge
                          v-if="entry.cell.match_status"
                          :text="COMPARISON_MATCH_STATUS_TEXT[entry.cell.match_status]"
                          :tone="comparisonMatchTone(entry.cell.match_status)"
                        />
                      </div>
                      <p v-if="entry.cell.source_status !== 'available'" class="cell-note">
                        来源不可查证
                      </p>
                      <div class="cell-foot">
                        <span v-if="entry.cell.evidence_count > 0" class="cell-evidence">
                          证据 {{ entry.cell.evidence_count }} 条
                        </span>
                        <el-button
                          v-if="entry.cell.source_item_id"
                          size="small"
                          text
                          type="primary"
                          :loading="sourceLoadingId === entry.cell.source_item_id"
                          @click="openSource(entry.cell)"
                        >
                          查看来源
                        </el-button>
                      </div>
                    </template>
                    <span v-else class="cell-empty">—</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </section>

          <!-- 手机横向卡片 -->
          <section class="comparison-cards" aria-label="比较卡片">
            <article
              v-for="card in displayCards"
              :key="`card-${card.column.property_id}`"
              class="comparison-card"
            >
              <h2 class="card-title">{{ card.column.property_name }}</h2>
              <div
                v-for="row in card.rows"
                :key="`${card.column.property_id}-${row.dimension.sort_order}`"
                class="card-row"
              >
                <p class="card-dimension">
                  {{ row.dimension.name }}
                  <span class="dimension-meta">{{ COMPARISON_DIMENSION_SOURCE_TEXT[row.dimension.source] }}</span>
                </p>
                <template v-if="row.cell !== undefined">
                  <p class="card-value" :class="{ 'cell-muted': cellIsMuted(row.cell) }">{{ cellValue(row.cell) }}</p>
                  <div class="cell-badges">
                    <StatusBadge
                      :text="COMPARISON_INFO_STATUS_TEXT[row.cell.info_status]"
                      :tone="comparisonInfoTone(row.cell.info_status)"
                    />
                    <StatusBadge
                      v-if="row.cell.match_status"
                      :text="COMPARISON_MATCH_STATUS_TEXT[row.cell.match_status]"
                      :tone="comparisonMatchTone(row.cell.match_status)"
                    />
                  </div>
                  <p v-if="row.cell.source_status !== 'available'" class="cell-note">来源不可查证</p>
                  <div class="cell-foot">
                    <span v-if="row.cell.evidence_count > 0" class="cell-evidence">
                      证据 {{ row.cell.evidence_count }} 条
                    </span>
                    <el-button
                      v-if="row.cell.source_item_id"
                      size="small"
                      text
                      type="primary"
                      :loading="sourceLoadingId === row.cell.source_item_id"
                      @click="openSource(row.cell)"
                    >
                      查看来源
                    </el-button>
                  </div>
                </template>
                <span v-else class="cell-empty">—</span>
              </div>
            </article>
          </section>
        </template>
      </template>

      <!-- F09 方案态（只读） -->
      <template v-else>
        <section class="rm-panel plan-head" aria-label="比较方案信息">
          <div>
            <h1 class="plan-title">{{ comparison.name }}</h1>
            <p class="plan-meta">所属计划：{{ plan.name }} · 参与房源 {{ comparison.property_ids.length }} 套</p>
          </div>
        </section>

        <el-alert
          type="info"
          :closable="false"
          show-icon
          title="M10 比较方案配置与生成暂缓"
        >
          <p class="deferred-note">
            创建方案、增删房源、编辑维度与生成快照尚未接入正式后端；本页只展示预置方案的只读信息。
            已有结果快照可直接查看，不提供新的匹配结论或“一键生成”。
          </p>
        </el-alert>

        <section class="rm-panel" aria-label="比较维度">
          <header class="section-head">
            <h2 class="section-title">比较维度（{{ sortedDimensions().length }}）</h2>
            <span class="section-hint">只读</span>
          </header>
          <EmptyState v-if="sortedDimensions().length === 0" title="暂无比较维度" compact />
          <ul v-else class="dimension-list">
            <li v-for="dimension in sortedDimensions()" :key="`${dimension.sort_order}-${dimension.name}`" class="dimension-item">
              <span class="dimension-order">{{ dimension.sort_order }}</span>
              <span class="dimension-name">{{ dimension.name }}</span>
              <StatusBadge :text="COMPARISON_DIMENSION_SOURCE_TEXT[dimension.source]" />
              <span v-if="dimension.item_code" class="dimension-code">{{ dimension.item_code }}</span>
              <span v-if="dimension.note" class="dimension-note">{{ dimension.note }}</span>
            </li>
          </ul>
        </section>

        <section class="rm-panel" aria-label="参与房源">
          <header class="section-head">
            <h2 class="section-title">参与房源（{{ comparison.property_ids.length }}）</h2>
          </header>
          <ul class="property-list">
            <li v-for="id in comparison.property_ids" :key="id" class="property-item">
              <router-link class="property-link" :to="`/plans/${planId}/properties/${id}`">
                {{ propertyName(id) }}
              </router-link>
              <StatusBadge
                v-if="propertyById(id) !== undefined"
                :text="PROPERTY_STATUS_TEXT[propertyById(id)?.status ?? 'considering']"
              />
              <span v-if="propertyById(id)?.status === 'abandoned' || propertyById(id)?.status === 'signed'" class="property-note">
                默认不进入新的比较
              </span>
            </li>
          </ul>
        </section>

        <section class="rm-panel" aria-label="历史结果">
          <header class="section-head">
            <h2 class="section-title">结果快照（{{ results.length }}）</h2>
            <span class="section-hint">快照不可变；过期只标记，不改内容</span>
          </header>
          <EmptyState
            v-if="results.length === 0"
            title="暂无比较结果"
            description="生成快照能力暂缓（M10）；当前没有可查看的预置结果。"
            compact
          />
          <ul v-else class="result-list">
            <li v-for="item in results" :key="item.id" class="result-item">
              <span class="result-time">{{ formatDateTime(item.created_at) }}</span>
              <StatusBadge
                :text="item.stale ? '可能过期' : '快照有效'"
                :tone="item.stale ? 'warning' : 'success'"
              />
              <el-button size="small" type="primary" class="rm-brand-btn" @click="openResult(item.id)">
                查看结果
              </el-button>
            </li>
          </ul>
        </section>
      </template>
    </template>

    <ItemSourceDrawer
      :item="sourceItem"
      :pid="sourcePid"
      :detail="sourceItem ?? undefined"
      @close="sourceItem = null"
    />
  </AppShell>
</template>

<style scoped>
.state-loading {
  padding: 24px 0;
  font-size: 13px;
  color: #6b7280;
}

.result-head,
.plan-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.result-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.result-title,
.plan-title {
  margin: 0;
  font-size: 18px;
  color: #111827;
}

.result-meta,
.plan-meta {
  margin: 6px 0 0;
  font-size: 13px;
  color: #6b7280;
}

.result-head-actions {
  display: flex;
  gap: 8px;
}

.stale-alert {
  margin-top: 12px;
}

.stale-reasons {
  margin: 4px 0 0;
  font-size: 12px;
  line-height: 1.6;
}

.result-summary {
  display: flex;
  gap: 16px;
  flex-wrap: wrap;
  margin-top: 12px;
  font-size: 13px;
  color: #374151;
}

.comparison-table-wrap {
  margin-top: 12px;
  overflow-x: auto;
}

.comparison-table {
  width: 100%;
  border-collapse: collapse;
  min-width: 720px;
}

.comparison-table th,
.comparison-table td {
  border: 1px solid #e4e7ed;
  padding: 10px;
  vertical-align: top;
  text-align: left;
}

.comparison-table thead th {
  background: #f8fafc;
  font-size: 13px;
  color: #374151;
}

.dimension-cell {
  width: 180px;
  background: #fbfcfe;
}

.dimension-name {
  display: block;
  font-size: 13px;
  font-weight: 600;
  color: #111827;
}

.dimension-meta {
  display: block;
  margin-top: 4px;
  font-size: 12px;
  color: #9ca3af;
}

.cell-value {
  font-size: 13px;
  color: #111827;
  line-height: 1.5;
  word-break: break-word;
}

.cell-muted {
  color: #9ca3af;
}

.cell-badges {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 6px;
}

.cell-note {
  margin: 6px 0 0;
  font-size: 12px;
  color: #b45309;
}

.cell-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-top: 8px;
}

.cell-evidence {
  font-size: 12px;
  color: #9ca3af;
}

.cell-empty {
  color: #cbd5e1;
}

.comparison-cards {
  display: none;
}

.deferred-note {
  margin: 4px 0 0;
  font-size: 12px;
  line-height: 1.6;
}

.section-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}

.section-title {
  margin: 0;
  font-size: 14px;
  color: #111827;
}

.section-hint {
  font-size: 12px;
  color: #9ca3af;
}

.dimension-list,
.property-list,
.result-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.dimension-item,
.property-item,
.result-item {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 8px 10px;
  border: 1px solid #e4e7ed;
  border-radius: 4px;
  background: #ffffff;
}

.dimension-order {
  display: inline-block;
  min-width: 18px;
  height: 18px;
  border-radius: 9px;
  background: #eef2f7;
  color: #4b5563;
  font-size: 11px;
  line-height: 18px;
  text-align: center;
}

.dimension-code,
.dimension-note,
.property-note {
  font-size: 12px;
  color: #9ca3af;
}

.property-link {
  font-size: 13px;
  color: #2e6cc5;
  text-decoration: none;
}

.property-link:hover {
  text-decoration: underline;
}

.result-time {
  font-size: 13px;
  color: #374151;
}

@media (max-width: 768px) {
  .comparison-table-wrap {
    display: none;
  }

  .comparison-cards {
    display: flex;
    gap: 10px;
    overflow-x: auto;
    padding-bottom: 8px;
    margin-top: 12px;
    scroll-snap-type: x proximity;
  }

  .comparison-card {
    flex: 0 0 84%;
    scroll-snap-align: start;
    background: #ffffff;
    border: 1px solid #e4e7ed;
    border-radius: 6px;
    padding: 12px;
    box-shadow: 0 0 8px rgba(0, 0, 0, 0.08);
  }

  .card-title {
    margin: 0 0 10px;
    font-size: 14px;
    color: #111827;
  }

  .card-row {
    padding: 8px 0;
    border-top: 1px solid #f1f5f9;
  }

  .card-dimension {
    margin: 0 0 4px;
    font-size: 12px;
    color: #6b7280;
  }

  .card-value {
    margin: 0;
    font-size: 13px;
    color: #111827;
    word-break: break-word;
  }
}
</style>
