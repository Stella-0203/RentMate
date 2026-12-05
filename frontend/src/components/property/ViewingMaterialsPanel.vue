<script setup lang="ts">
/**
 * F21 看房图片/附件
 *
 * 上传复用 MaterialUploadPanel；上传后自动把材料关联到本次看房（viewing_record）。
 * 显示本次看房已关联的材料，点击复用 MaterialDetailDrawer / MaterialContentPanel 查看原文。
 * 契约没有 GET /materials/{mid}/links，当前引用仍从 impact.links 读取；
 * 关联信息失败时不显示“暂无图片”，而是明确提示数据不完整。
 */
import { computed, onBeforeUnmount, reactive, ref, watch } from "vue"
import { ElMessage } from "element-plus"
import { apiRequest } from "../../api/client"
import { fetchAllPages } from "../../utils/paging"
import { describeApiError, isConflictError } from "../../utils/errors"
import { formatMaterialSize, isImageMaterial } from "../../utils/materials"
import EmptyState from "../EmptyState.vue"
import ErrorState from "../ErrorState.vue"
import MaterialDetailDrawer from "./MaterialDetailDrawer.vue"
import MaterialStatusBadge from "./MaterialStatusBadge.vue"
import MaterialUploadPanel from "./MaterialUploadPanel.vue"
import type { Material, MaterialImpact, MaterialLink, Viewing } from "../../types/api"

const props = withDefaults(
  defineProps<{
    viewing: Viewing | null
    pid: string
    /** 历史轮次只读：允许查看图片/附件，不允许新增或关联 */
    readOnly?: boolean
    /** 外部触发的刷新令牌（观察级材料关联成功后让列表同步） */
    refreshToken?: number
  }>(),
  { readOnly: false, refreshToken: 0 },
)

interface ImpactState {
  impact: MaterialImpact | null
  error: string | null
  loading: boolean
}

const materials = ref<Material[]>([])
const impactStates = reactive<Record<string, ImpactState>>({})
const loading = ref(false)
const error = ref<string | null>(null)
const showUpload = ref(false)
const detailId = ref<string | null>(null)
const uploadLinkError = ref<string | null>(null)

let requestSeq = 0

const detailMaterial = computed(() => {
  if (detailId.value === null) {
    return null
  }
  return materials.value.find((material) => material.id === detailId.value) ?? null
})

const observationIds = computed(
  () => new Set((props.viewing?.observations ?? []).map((observation) => observation.id)),
)

function linkFor(materialId: string): MaterialLink | undefined {
  const viewing = props.viewing
  if (viewing === null) {
    return undefined
  }
  const impact = impactStates[materialId]?.impact
  return impact?.links.find((link) => {
    if (link.target_type === "viewing_record") {
      return link.target_id === viewing.id
    }
    if (link.target_type === "viewing_observation") {
      return observationIds.value.has(link.target_id)
    }
    return false
  })
}

const linkedMaterials = computed(() =>
  materials.value.filter((material) => linkFor(material.id) !== undefined),
)

const linkErrors = computed(() =>
  Object.values(impactStates).filter((state) => state.error !== null).length,
)

function ensureImpactState(materialId: string): ImpactState {
  let state = impactStates[materialId]
  if (state === undefined) {
    state = { impact: null, error: null, loading: false }
    impactStates[materialId] = state
  }
  return state
}

async function loadMaterials(): Promise<void> {
  const viewing = props.viewing
  if (viewing === null || props.pid === "") {
    materials.value = []
    return
  }
  requestSeq += 1
  const seq = requestSeq
  loading.value = true
  error.value = null
  uploadLinkError.value = null
  for (const key of Object.keys(impactStates)) {
    delete impactStates[key]
  }
  try {
    const list = await fetchAllPages<Material>(
      `/properties/${props.pid}/materials`,
      () => seq === requestSeq,
    )
    if (list === null || seq !== requestSeq) {
      return
    }
    materials.value = list.map((material) => ({ ...material }))
    await Promise.all(
      materials.value.map(async (material) => {
        const state = ensureImpactState(material.id)
        state.loading = true
        try {
          const response = await apiRequest<MaterialImpact>({
            path: `/materials/${material.id}/impact`,
          })
          if (seq !== requestSeq) {
            return
          }
          if (response.body === null) {
            state.error = "引用信息为空"
            return
          }
          state.impact = response.body
        } catch (err) {
          if (seq === requestSeq) {
            state.error = describeApiError(err)
            state.impact = null
          }
        } finally {
          if (seq === requestSeq) {
            state.loading = false
          }
        }
      }),
    )
  } catch (err) {
    if (seq !== requestSeq) {
      return
    }
    materials.value = []
    error.value = describeApiError(err)
  } finally {
    if (seq === requestSeq) {
      loading.value = false
    }
  }
}

async function onMaterialUploaded(material: Material): Promise<void> {
  const viewing = props.viewing
  if (viewing === null) {
    return
  }
  if (props.readOnly) {
    uploadLinkError.value = "历史轮次只读，不能添加图片/附件；请开始新的看房记录。"
    return
  }
  uploadLinkError.value = null
  try {
    await apiRequest<null>({
      method: "POST",
      path: `/materials/${material.id}/links`,
      body: { target_type: "viewing_record", target_id: viewing.id },
    })
    ElMessage.success(
      isImageMaterial(material)
        ? "图片已保存（不解析）并关联到本次看房"
        : "材料已上传并关联到本次看房",
    )
  } catch (err) {
    if (isConflictError(err)) {
      ElMessage.info("材料已关联到本次看房")
    } else {
      uploadLinkError.value = `材料已上传，但关联本次看房失败：${describeApiError(err)}`
    }
  }
  await loadMaterials()
}

function openDetail(material: Material): void {
  detailId.value = material.id
}

function closeDetail(): void {
  detailId.value = null
}

watch(
  () => props.viewing?.id,
  () => {
    requestSeq += 1
    showUpload.value = false
    detailId.value = null
    uploadLinkError.value = null
    void loadMaterials()
  },
  { immediate: true },
)

watch(
  () => props.refreshToken,
  () => {
    if (props.viewing !== null) {
      void loadMaterials()
    }
  },
)

onBeforeUnmount(() => {
  requestSeq += 1
})
</script>

<template>
  <section class="viewing-materials" aria-label="看房图片与附件">
    <header class="section-head">
      <div>
        <h4 class="section-title">图片 / 附件</h4>
        <p class="section-desc">
          <template v-if="props.readOnly">
            历史轮次只读：可查看本次看房已关联的图片/附件，不能新增或关联新材料。
          </template>
          <template v-else>
            通过材料上传添加图片或附件，并关联到本次看房；图片只保存、不解析。查看原文复用材料详情抽屉。
          </template>
        </p>
      </div>
      <div class="section-actions">
        <el-button size="small" :disabled="loading" @click="loadMaterials">刷新</el-button>
        <el-button v-if="!props.readOnly" size="small" @click="showUpload = !showUpload">
          {{ showUpload ? "收起上传" : "添加图片/附件" }}
        </el-button>
      </div>
    </header>

    <MaterialUploadPanel
      v-if="!props.readOnly && showUpload && props.viewing !== null"
      :pid="props.pid"
      @uploaded="onMaterialUploaded"
    />

    <el-alert
      v-if="uploadLinkError !== null"
      type="error"
      :title="uploadLinkError"
      show-icon
      :closable="false"
    />

    <p v-if="loading" class="section-loading">正在加载看房图片/附件…</p>

    <ErrorState
      v-else-if="error !== null"
      :message="error"
      hint="材料列表加载失败，请重试。"
      @retry="loadMaterials"
    />

    <template v-else>
      <el-alert
        v-if="linkErrors > 0"
        type="warning"
        :title="`${linkErrors} 个材料的关联信息加载失败，图片/附件列表可能不完整。`"
        show-icon
        :closable="false"
      >
        <el-button size="small" @click="loadMaterials">重试</el-button>
      </el-alert>

      <EmptyState
        v-if="linkedMaterials.length === 0 && linkErrors === 0"
        title="本次看房还没有图片/附件"
        :description="
          props.readOnly
            ? '历史轮次没有已关联的图片/附件。'
            : '可点击“添加图片/附件”上传，上传后自动关联到本次看房。'
        "
        compact
      />

      <div v-else-if="linkedMaterials.length > 0" class="material-list">
        <article
          v-for="material in linkedMaterials"
          :key="material.id"
          class="material-card"
        >
          <div class="material-main">
            <h5 class="material-name">{{ material.original_filename }}</h5>
            <p class="material-meta">
              {{ material.mime_type }} · {{ formatMaterialSize(material.byte_size) }}
            </p>
          </div>
          <MaterialStatusBadge :material="material" />
          <el-button size="small" @click="openDetail(material)">查看详情</el-button>
        </article>
      </div>
    </template>

    <MaterialDetailDrawer :material="detailMaterial" @close="closeDetail" />
  </section>
</template>

<style scoped>
.viewing-materials {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding-top: 12px;
  border-top: 1px solid #eef1f5;
}

.section-head {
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

.section-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.section-loading {
  margin: 0;
  font-size: 12px;
  color: #6b7280;
}

.material-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.material-card {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 8px 10px;
  border: 1px solid #e5e7eb;
  border-radius: 4px;
  background: #ffffff;
}

.material-main {
  min-width: 0;
  flex: 1;
}

.material-name {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: #111827;
  overflow-wrap: anywhere;
}

.material-meta {
  margin: 3px 0 0;
  font-size: 11px;
  color: #6b7280;
  overflow-wrap: anywhere;
}

@media (max-width: 768px) {
  .section-head {
    flex-direction: column;
  }

  .section-actions {
    width: 100%;
  }

  .section-actions :deep(.el-button) {
    flex: 1;
  }
}
</style>
