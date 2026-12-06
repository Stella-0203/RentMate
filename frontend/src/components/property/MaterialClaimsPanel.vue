<script setup lang="ts">
/**
 * F06 材料级 Claims（提取候选）面板
 *
 * 契约：GET /materials/{mid}/claims → {items: Item[]}
 * 说明：材料级候选在当前契约中没有独立处置接口（claims/{id}/dispose 只服务沟通/看房条目）。
 *   - 本面板只读展示候选信息项与来源状态；
 *   - 不把 pending 候选显示为已确认事实；
 *   - 不擅自实现已暂停的沟通 Claim archive；
 *   - 需要处置时跳转档案页签，由正式的信息项确认/排除/复核入口处理。
 */
import { computed, ref, watch } from "vue"
import { useRoute } from "vue-router"
import { ElMessage } from "element-plus"
import { apiRequest } from "../../api/client"
import { describeApiError, isNotFoundError } from "../../utils/errors"
import { formatItemValue } from "../../utils/item-value"
import {
  ITEM_CONFIRM_STATUS_TEXT,
  ITEM_SOURCE_STATUS_TEXT,
  ITEM_VALUE_TYPE_TEXT,
} from "../../types/enums"
import EmptyState from "../EmptyState.vue"
import ErrorState from "../ErrorState.vue"
import StatusBadge from "../StatusBadge.vue"
import ItemSourceDrawer from "./ItemSourceDrawer.vue"
import type { Item, ItemDetail } from "../../types/api"

const props = defineProps<{ materialId: string | null }>()

const route = useRoute()

const items = ref<Item[]>([])
const loading = ref(false)
const error = ref<string | null>(null)
const selectedItem = ref<Item | null>(null)
const selectedDetail = ref<ItemDetail | null>(null)
const sourceOpeningId = ref<string | null>(null)

let requestSeq = 0
let sourceSeq = 0

const archiveLink = computed(() => {
  const planId = typeof route.params.planId === "string" ? route.params.planId : ""
  const pid = typeof route.params.pid === "string" ? route.params.pid : ""
  if (planId === "" || pid === "") {
    return ""
  }
  return `/plans/${planId}/properties/${pid}?tab=archive`
})

/** 已确认事项集中为一个列表卡片；其余状态保持原有卡片列表 */
const confirmedItems = computed(() =>
  items.value.filter((item) => item.confirm_status === "confirmed"),
)
const otherItems = computed(() =>
  items.value.filter((item) => item.confirm_status !== "confirmed"),
)

function confirmTone(status: Item["confirm_status"]): "neutral" | "success" | "warning" | "danger" {
  if (status === "confirmed") {
    return "success"
  }
  if (status === "excluded") {
    return "neutral"
  }
  return "warning"
}

async function loadItems(): Promise<void> {
  requestSeq += 1
  const seq = requestSeq
  items.value = []
  error.value = null
  if (props.materialId === null) {
    loading.value = false
    return
  }
  loading.value = true
  try {
    const response = await apiRequest<{ items: Item[] }>({
      path: `/materials/${props.materialId}/claims`,
    })
    if (seq !== requestSeq) {
      return
    }
    if (response.body === null) {
      error.value = "材料候选响应为空，请重试"
      return
    }
    items.value = response.body.items
  } catch (err) {
    if (seq !== requestSeq) {
      return
    }
    error.value = isNotFoundError(err)
      ? "材料不存在或不可访问"
      : describeApiError(err)
  } finally {
    if (seq === requestSeq) {
      loading.value = false
    }
  }
}

watch(() => props.materialId, () => {
  sourceSeq += 1
  selectedItem.value = null
  selectedDetail.value = null
  sourceOpeningId.value = null
  void loadItems()
}, { immediate: true })

/* ---------------------------------------------------------------------------
 * 来源抽屉
 *
 * 材料候选列表（GET /materials/{mid}/claims）只返回 Item，不含来源断言；
 * ItemSourceDrawer 从 detail.assertions 读取陈述与原文入口，因此打开前先按
 * 信息项 id 读取 GET /items/{iid}（与档案页 openSource 口径一致），避免抽屉空状态。
 * ------------------------------------------------------------------------- */

async function openSource(item: Item): Promise<void> {
  sourceSeq += 1
  const seq = sourceSeq
  sourceOpeningId.value = item.id
  try {
    const response = await apiRequest<ItemDetail>({ path: `/items/${item.id}` })
    if (seq !== sourceSeq) {
      return
    }
    if (response.body === null) {
      ElMessage.error("信息项详情为空，请重试")
      return
    }
    selectedItem.value = item
    selectedDetail.value = response.body
  } catch (err) {
    if (seq === sourceSeq) {
      ElMessage.error(describeApiError(err))
    }
  } finally {
    if (seq === sourceSeq) {
      sourceOpeningId.value = null
    }
  }
}

function closeSource(): void {
  sourceSeq += 1
  sourceOpeningId.value = null
  selectedItem.value = null
  selectedDetail.value = null
}
</script>

<template>
  <section class="material-claims" aria-label="材料提取事项">
    <header class="claims-head">
      <div>
        <h4 class="section-title">从材料中整理出的信息（{{ items.length }}）</h4>
        <p v-if="otherItems.length > 0" class="section-desc">
          下面这些信息还没有确认，不能当作已确认事实。
        </p>
      </div>
      <el-button size="small" :disabled="loading" @click="loadItems">刷新</el-button>
    </header>

    <p v-if="loading" class="state-loading">正在加载提取候选…</p>
    <ErrorState
      v-else-if="error !== null"
      :message="error"
      hint="材料提取事项加载失败，请重试。"
      @retry="loadItems"
    />

    <template v-else>
      <EmptyState
        v-if="items.length === 0"
        title="这份材料还没有整理出信息"
        description="上传或识别后，这里会显示材料里提到的信息。"
        compact
      />

      <template v-else>
        <section v-if="confirmedItems.length > 0" class="confirmed-section">
          <h5 class="group-title">已确认的信息（{{ confirmedItems.length }}）</h5>
          <div class="confirmed-card">
            <div
              v-for="item in confirmedItems"
              :key="item.id"
              class="confirmed-row"
            >
              <div class="confirmed-main">
                <span class="confirmed-name">{{ item.name }}</span>
                <span class="confirmed-value">{{ formatItemValue(item) }}</span>
              </div>
              <div class="confirmed-side">
                <StatusBadge
                  v-if="item.has_open_difference"
                  text="存在差异"
                  tone="warning"
                />
                <StatusBadge
                  v-if="item.source_status !== 'available'"
                  :text="ITEM_SOURCE_STATUS_TEXT[item.source_status]"
                  :tone="item.source_status === 'unavailable' ? 'purple' : 'warning'"
                />
                <el-button
                  size="small"
                  text
                  type="primary"
                  :loading="sourceOpeningId === item.id"
                  @click="openSource(item)"
                >
                  查看来源
                </el-button>
              </div>
            </div>
          </div>
        </section>

        <section v-if="otherItems.length > 0" class="other-section">
          <h5 class="group-title">待确认或其他信息（{{ otherItems.length }}）</h5>
          <ul class="claim-list">
            <li v-for="item in otherItems" :key="item.id" class="claim-item">
              <div class="claim-main">
                <div class="claim-title-row">
                  <span class="claim-name">{{ item.name }}</span>
                  <StatusBadge
                    :text="ITEM_CONFIRM_STATUS_TEXT[item.confirm_status]"
                    :tone="confirmTone(item.confirm_status)"
                  />
                  <StatusBadge
                    v-if="item.has_open_difference"
                    text="存在差异"
                    tone="warning"
                  />
                </div>
                <p class="claim-value">{{ formatItemValue(item) }}</p>
                <p class="claim-meta">
                  {{ ITEM_VALUE_TYPE_TEXT[item.value_type] }} ·
                  {{ ITEM_SOURCE_STATUS_TEXT[item.source_status] }} ·
                  断言 {{ item.assertion_count }} 条
                </p>
              </div>
              <el-button
                size="small"
                text
                type="primary"
                :loading="sourceOpeningId === item.id"
                @click="openSource(item)"
              >
                查看来源
              </el-button>
            </li>
          </ul>

          <p class="claims-note">
            材料级候选没有独立处置接口；如需确认、排除或复核，请到
            <router-link v-if="archiveLink !== ''" :to="archiveLink" class="archive-link">去档案处理</router-link>
            <span v-else>去档案处理</span>
            按信息项操作。本面板不自动确认，也不把候选内容当作已知事实。
          </p>
        </section>
      </template>
    </template>

    <ItemSourceDrawer
      :item="selectedItem"
      :pid="selectedItem?.property_id ?? ''"
      :detail="selectedDetail ?? undefined"
      @close="closeSource"
    />
  </section>
</template>

<style scoped>
.material-claims {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 12px;
  border-top: 1px solid var(--rm-border-soft);
}

.claims-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.section-title {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--rm-text-strong);
}

.section-desc {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.state-loading {
  margin: 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
}

.confirmed-section,
.other-section {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.group-title {
  margin: 0;
  font-size: 13px;
  font-weight: 650;
  color: var(--rm-text-strong);
}

.confirmed-card {
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: #ffffff;
  overflow: hidden;
}

.confirmed-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
}

.confirmed-row + .confirmed-row {
  border-top: 1px solid var(--rm-border-soft);
}

.confirmed-main {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
  min-width: 0;
}

.confirmed-name {
  flex-shrink: 0;
  font-size: 13px;
  font-weight: 650;
  color: var(--rm-text-strong);
}

.confirmed-value {
  font-size: 13px;
  color: var(--rm-text);
  overflow-wrap: anywhere;
}

.confirmed-side {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
  flex-shrink: 0;
}

.claim-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.claim-item {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 10px;
  border: 1px solid var(--rm-border);
  border-radius: var(--rm-radius);
  background: #ffffff;
}

.claim-main {
  min-width: 0;
}

.claim-title-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.claim-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--rm-text-strong);
}

.claim-value {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--rm-text);
  overflow-wrap: anywhere;
}

.claim-meta {
  margin: 3px 0 0;
  font-size: 11px;
  color: var(--rm-text-muted);
}

.claims-note {
  margin: 0;
  font-size: 11px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.archive-link {
  color: var(--rm-primary-strong);
  text-decoration: none;
}

.archive-link:hover {
  text-decoration: underline;
}

@media (max-width: 768px) {
  .confirmed-row {
    flex-direction: column;
    gap: 4px;
  }

  .confirmed-side {
    width: 100%;
  }
}
</style>
