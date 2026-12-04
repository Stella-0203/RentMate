<script setup lang="ts">
/**
 * F25 核对单项详情（抽屉）
 *
 * 契约：GET /verification-items/{viid}。M08 暂缓，本组件只读：
 * 不提供接受/修改/忽略/手填摘录，不推断任务完成或签约安全。
 */
import { ref, watch } from "vue"
import { apiRequest } from "../../api/client"
import { describeApiError, isNotFoundError } from "../../utils/errors"
import { verificationDispositionTone, verificationTextMatchTone } from "../../utils/verifications"
import {
  VERIFICATION_DISPOSITION_TEXT,
  VERIFICATION_EVIDENCE_ROLE_TEXT,
  VERIFICATION_ITEM_CODE_TEXT,
  VERIFICATION_TEXT_MATCH_TEXT,
} from "../../types/enums"
import EmptyState from "../EmptyState.vue"
import ErrorState from "../ErrorState.vue"
import StatusBadge from "../StatusBadge.vue"
import type { VerificationItem } from "../../types/api"

const props = defineProps<{ itemId: string | null }>()
const emit = defineEmits<{ (event: "close"): void }>()

const item = ref<VerificationItem | null>(null)
const loading = ref(false)
const error = ref<string | null>(null)

let requestSeq = 0

function formatLocator(locator: VerificationItem["locator"]): string {
  if (locator === null || locator === undefined) {
    return "—"
  }
  const parts: string[] = []
  if (locator.page !== null && locator.page !== undefined) {
    parts.push(`第 ${locator.page} 页`)
  }
  if (locator.char_start !== null && locator.char_start !== undefined) {
    parts.push(`字符 ${locator.char_start}–${locator.char_end ?? "?"}`)
  }
  return parts.length === 0 ? "—" : parts.join(" · ")
}

async function loadItem(): Promise<void> {
  requestSeq += 1
  const seq = requestSeq
  item.value = null
  error.value = null
  if (props.itemId === null) {
    return
  }
  loading.value = true
  try {
    const response = await apiRequest<VerificationItem>({
      path: `/verification-items/${props.itemId}`,
    })
    if (seq !== requestSeq) {
      return
    }
    if (response.body === null) {
      error.value = "核对单项响应为空，请重试"
      return
    }
    item.value = response.body
  } catch (err) {
    if (seq !== requestSeq) {
      return
    }
    error.value = isNotFoundError(err) ? "核对单项不存在或不可访问" : describeApiError(err)
  } finally {
    if (seq === requestSeq) {
      loading.value = false
    }
  }
}

watch(() => props.itemId, () => void loadItem(), { immediate: true })
</script>

<template>
  <el-drawer
    :model-value="props.itemId !== null"
    :with-header="false"
    size="min(100vw, 560px)"
    class="verification-item-drawer"
    @close="emit('close')"
  >
    <div class="item-drawer">
      <header class="drawer-head">
        <div>
          <h3 class="drawer-title">核对单项</h3>
          <p class="drawer-sub">M08 暂缓：单项处置按钮未接入，本抽屉只读。</p>
        </div>
        <el-button size="small" @click="emit('close')">关闭</el-button>
      </header>

      <p v-if="loading" class="state-loading">正在加载核对单项…</p>
      <ErrorState
        v-else-if="error !== null"
        :message="error"
        hint="核对单项加载失败，请重试。"
        @retry="loadItem"
      />

      <template v-else-if="item !== null">
        <section class="drawer-section" aria-label="核对项基本信息">
          <div class="title-row">
            <h4 class="item-title">{{ VERIFICATION_ITEM_CODE_TEXT[item.item_code] }}</h4>
            <StatusBadge
              :text="VERIFICATION_DISPOSITION_TEXT[item.disposition]"
              :tone="verificationDispositionTone(item.disposition)"
            />
          </div>
          <dl class="meta-list">
            <div class="meta-row">
              <dt>检索结果</dt>
              <dd>{{ item.found ? "已检索到相关条款" : "未检索到相关条款" }}</dd>
            </div>
            <div class="meta-row">
              <dt>字面判断</dt>
              <dd>
                <StatusBadge
                  v-if="item.text_match"
                  :text="VERIFICATION_TEXT_MATCH_TEXT[item.text_match]"
                  :tone="verificationTextMatchTone(item.text_match)"
                />
                <span v-else>—</span>
              </dd>
            </div>
            <div class="meta-row">
              <dt>原文定位</dt>
              <dd>{{ formatLocator(item.locator) }}</dd>
            </div>
          </dl>
          <p v-if="item.display_hint" class="hint-text">{{ item.display_hint }}</p>
        </section>

        <section class="drawer-section" aria-label="合同摘录">
          <h4 class="section-title">合同摘录</h4>
          <p v-if="item.excerpt" class="excerpt">{{ item.excerpt }}</p>
          <EmptyState v-else title="没有摘录" description="未检索到相关条款时不提供摘录。" compact />
          <p v-if="item.manual_excerpt" class="manual-excerpt">
            手填摘录：{{ item.manual_excerpt }}
          </p>
        </section>

        <section class="drawer-section" aria-label="档案值">
          <h4 class="section-title">档案有效值</h4>
          <p v-if="item.archive_value" class="excerpt">{{ item.archive_value }}</p>
          <EmptyState v-else title="没有可比对的档案值" compact />
        </section>

        <section class="drawer-section" aria-label="核对证据">
          <h4 class="section-title">证据（{{ item.evidence.length }}）</h4>
          <EmptyState v-if="item.evidence.length === 0" title="暂无可展示证据" compact />
          <ul v-else class="evidence-list">
            <li v-for="(evidence, index) in item.evidence" :key="`${index}-${evidence.role ?? 'role'}`" class="evidence-item">
              <StatusBadge
                v-if="evidence.role"
                :text="VERIFICATION_EVIDENCE_ROLE_TEXT[evidence.role]"
              />
              <span class="evidence-label">{{ evidence.label ?? "未命名证据" }}</span>
              <p v-if="evidence.excerpt" class="evidence-excerpt">{{ evidence.excerpt }}</p>
            </li>
          </ul>
        </section>

        <p v-if="item.disposition_note" class="disposition-note">
          处置备注：{{ item.disposition_note }}
        </p>
      </template>
    </div>
  </el-drawer>
</template>

<style scoped>
.item-drawer {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.drawer-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.drawer-title {
  margin: 0;
  font-size: 16px;
  color: #111827;
}

.drawer-sub {
  margin: 4px 0 0;
  font-size: 12px;
  color: #6b7280;
}

.state-loading {
  margin: 0;
  font-size: 13px;
  color: #6b7280;
}

.drawer-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.item-title {
  margin: 0;
  font-size: 14px;
  color: #111827;
}

.section-title {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: #374151;
}

.meta-list {
  margin: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.meta-row {
  display: flex;
  gap: 8px;
  font-size: 13px;
}

.meta-row dt {
  flex: 0 0 72px;
  color: #6b7280;
}

.meta-row dd {
  margin: 0;
  color: #374151;
}

.hint-text {
  margin: 0;
  font-size: 12px;
  color: #b45309;
  line-height: 1.6;
}

.excerpt {
  margin: 0;
  padding: 8px 10px;
  border-left: 2px solid #9cc3fb;
  background: #f8fbff;
  font-size: 13px;
  color: #374151;
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
}

.manual-excerpt {
  margin: 0;
  font-size: 12px;
  color: #6b7280;
}

.evidence-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.evidence-item {
  padding: 8px 10px;
  border: 1px solid #e4e7ed;
  border-radius: 4px;
  background: #ffffff;
}

.evidence-label {
  margin-left: 8px;
  font-size: 13px;
  color: #374151;
}

.evidence-excerpt {
  margin: 6px 0 0;
  font-size: 12px;
  color: #6b7280;
  line-height: 1.6;
}

.disposition-note {
  margin: 0;
  font-size: 12px;
  color: #6b7280;
}
</style>
