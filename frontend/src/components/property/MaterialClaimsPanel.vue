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
import type { Item } from "../../types/api"

const props = defineProps<{ materialId: string | null }>()

const route = useRoute()

const items = ref<Item[]>([])
const loading = ref(false)
const error = ref<string | null>(null)
const selectedItem = ref<Item | null>(null)

let requestSeq = 0

const archiveLink = computed(() => {
  const planId = typeof route.params.planId === "string" ? route.params.planId : ""
  const pid = typeof route.params.pid === "string" ? route.params.pid : ""
  if (planId === "" || pid === "") {
    return ""
  }
  return `/plans/${planId}/properties/${pid}?tab=archive`
})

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

watch(() => props.materialId, () => void loadItems(), { immediate: true })
</script>

<template>
  <section class="material-claims" aria-label="材料提取候选">
    <header class="claims-head">
      <div>
        <h4 class="section-title">提取候选（{{ items.length }}）</h4>
        <p class="section-desc">
          本材料参与产生或支撑的信息项候选。候选未经确认不是已确认档案，也不会因为出现在这里
          而自动进入比较或问题依据。
        </p>
      </div>
      <el-button size="small" :disabled="loading" @click="loadItems">刷新</el-button>
    </header>

    <p v-if="loading" class="state-loading">正在加载提取候选…</p>
    <ErrorState
      v-else-if="error !== null"
      :message="error"
      hint="材料提取候选加载失败，请重试。"
      @retry="loadItems"
    />

    <template v-else>
      <EmptyState
        v-if="items.length === 0"
        title="暂无提取候选"
        description="该材料尚未产生可展示的信息项候选；Mock/后端未返回候选时，本页不自行编造。"
        compact
      />

      <ul v-else class="claim-list">
        <li v-for="item in items" :key="item.id" class="claim-item">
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
          <el-button size="small" text type="primary" @click="selectedItem = item">
            查看来源
          </el-button>
        </li>
      </ul>

      <p class="claims-note">
        材料级候选没有独立处置接口；如需确认、排除或复核，请到
        <router-link v-if="archiveLink !== ''" :to="archiveLink" class="archive-link">档案页签</router-link>
        <span v-else>档案页签</span>
        按信息项操作。本面板不自动确认，也不把候选内容当作已知事实。
      </p>
    </template>

    <ItemSourceDrawer
      :item="selectedItem"
      :pid="selectedItem?.property_id ?? ''"
      @close="selectedItem = null"
    />
  </section>
</template>

<style scoped>
.material-claims {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 12px;
  border-top: 1px solid #eef1f5;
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
  color: #111827;
}

.section-desc {
  margin: 4px 0 0;
  font-size: 12px;
  color: #6b7280;
  line-height: 1.6;
}

.state-loading {
  margin: 0;
  font-size: 12px;
  color: #6b7280;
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
  border: 1px solid #e4e7ed;
  border-radius: 4px;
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
  color: #111827;
}

.claim-value {
  margin: 4px 0 0;
  font-size: 13px;
  color: #374151;
  overflow-wrap: anywhere;
}

.claim-meta {
  margin: 3px 0 0;
  font-size: 11px;
  color: #9ca3af;
}

.claims-note {
  margin: 0;
  font-size: 11px;
  color: #6b7280;
  line-height: 1.6;
}

.archive-link {
  color: #2e6cc5;
  text-decoration: none;
}

.archive-link:hover {
  text-decoration: underline;
}
</style>
