<script setup lang="ts">
/**
 * 公共应用外壳（D2-B3-A）
 *
 * 职责边界：
 *   - 只提供「品牌 + 页头 + 页面主体」的公共结构：标题、可选返回入口、可选
 *     上下文/操作插槽、固定右侧账号区域；不写死任何业务页面的标题与上下文；
 *   - 用户信息一律来自 Auth Store（requiresAuth 守卫保证到达本组件时已登录），不硬编码；
 *   - 账号菜单 click 触发（触屏可用）：隐私说明复用共享 PrivacyDialog，
 *     退出登录转调 Auth Store 的 logout——失败时 Store 保留登录态，本组件只提示、不清用户、不跳转；
 *     管理员额外显示“后台管理”入口，普通用户不可见；
 *   - 计划切换器、全局任务提示、业务上下文 Store 均不在本组件实现（B3 决策，
 *     后续页面经 context/actions 插槽自行扩展页头内容）。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue"
import { useRouter } from "vue-router"
import { ElMessage } from "element-plus"
import { useAuthStore } from "../stores/auth"
import PrivacyDialog from "./PrivacyDialog.vue"
import AiBindingDialog from "./AiBindingDialog.vue"
import { resetAiStatus, startAiPolling, stopAiPolling } from "../stores/ai"

const props = defineProps<{
  /** 页面标题（过长自动截断，不换行） */
  title: string
  /** 可选返回目标路由；传入时显示返回入口，未传入不显示 */
  backTo?: string
}>()

const router = useRouter()
const auth = useAuthStore()

/** 只有管理员可见后台入口；普通用户保持原菜单。 */
const isAdmin = computed(() => auth.user?.role === "admin")
/** 只有普通用户可绑定/授权本机智能识别；管理员不能代替普通用户操作。 */
const isNormalUser = computed(() => auth.user?.role === "user")
const aiBindingVisible = ref(false)

/** 隐私说明弹窗开关（弹窗实例归本组件持有，AuthPage 与本组件不同页面互不冲突） */
const privacyVisible = ref(false)
/** 退出请求进行中：期间禁用退出菜单项，防止重复提交 */
const loggingOut = ref(false)

/**
 * 账号区显示名：display_name 为空回退邮箱；再兜底固定占位文案
 * （正常由守卫保证已登录，占位仅防御 Store 尚未就绪的边缘时刻）
 */
const displayName = computed(() => {
  const name = auth.user?.display_name.trim() ?? ""
  if (name !== "") {
    return name
  }
  const email = auth.user?.email.trim() ?? ""
  return email !== "" ? email : "账号"
})

/** 账号头像只做视觉标识，不参与身份判断 */
const accountInitial = computed(() => {
  const first = displayName.value.trim().charAt(0)
  return first !== "" ? first.toUpperCase() : "R"
})

async function handleLogout(): Promise<void> {
  if (loggingOut.value) {
    return
  }
  loggingOut.value = true
  try {
    await auth.logout()
    // 成功：Store 已清空本地用户，离开受保护页面（守卫此时放行 guestOnly 的 /auth）
    await router.replace("/auth")
  } catch {
    // 失败：Store 保证保留登录态；只提示，不清用户、不跳转
    ElMessage.error("退出未完成，请再试一次")
  } finally {
    loggingOut.value = false
  }
}

/** 账号菜单指令分发（参数类型与 ElDropdown command 事件对齐，不使用 any） */
function handleCommand(command: string | number | object): void {
  if (command === "privacy") {
    privacyVisible.value = true
  } else if (command === "ai-binding") {
    aiBindingVisible.value = true
  } else if (command === "admin") {
    void router.push("/admin")
  } else if (command === "logout") {
    void handleLogout()
  }
}

function syncAiStatusPolling(): void {
  if (isNormalUser.value) {
    void startAiPolling()
  } else {
    stopAiPolling()
    resetAiStatus()
  }
}

onMounted(() => {
  syncAiStatusPolling()
})

watch(
  () => `${auth.user?.id ?? ""}:${auth.user?.role ?? ""}`,
  () => {
    stopAiPolling()
    resetAiStatus()
    syncAiStatusPolling()
  },
)

onBeforeUnmount(() => {
  stopAiPolling()
})
</script>

<template>
  <div class="app-shell">
    <header class="shell-header">
      <div class="shell-header-main">
        <div class="shell-brand" aria-label="RentMate">
          <span class="brand-mark">R</span>
          <span class="brand-word">RentMate</span>
        </div>

        <span class="shell-divider" aria-hidden="true"></span>

        <div class="shell-title-area" :class="{ 'has-back': props.backTo !== undefined }">
          <router-link v-if="props.backTo" :to="props.backTo" class="shell-back">
            <span class="back-arrow" aria-hidden="true">←</span>
            <span>返回</span>
          </router-link>
          <h1 class="shell-title">{{ props.title }}</h1>
          <div v-if="$slots.context" class="shell-context">
            <slot name="context" />
          </div>
        </div>

        <div v-if="$slots.actions" class="shell-actions">
          <slot name="actions" />
        </div>

        <el-dropdown class="shell-account" trigger="click" placement="bottom-end" @command="handleCommand">
          <button type="button" class="account-trigger">
            <span class="account-avatar">{{ accountInitial }}</span>
            <span class="account-name">{{ displayName }}</span>
            <span class="account-caret" aria-hidden="true">▾</span>
          </button>
          <template #dropdown>
            <el-dropdown-menu class="account-menu">
              <el-dropdown-item disabled class="account-info">
                <div class="account-info-name">{{ displayName }}</div>
                <div class="account-info-email" :title="auth.user?.email ?? ''">{{ auth.user?.email ?? "" }}</div>
              </el-dropdown-item>
              <el-dropdown-item
                v-if="isNormalUser"
                command="ai-binding"
                data-testid="ai-binding-entry"
              >
                智能识别绑定
              </el-dropdown-item>
              <el-dropdown-item :divided="!isAdmin" command="privacy">隐私说明</el-dropdown-item>
              <el-dropdown-item
                v-if="isAdmin"
                divided
                command="admin"
                data-testid="admin-entry"
              >
                后台管理
              </el-dropdown-item>
              <el-dropdown-item command="logout" :disabled="loggingOut">退出登录</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>
    </header>

    <main class="shell-body">
      <slot />
    </main>

    <PrivacyDialog v-model="privacyVisible" />
    <AiBindingDialog
      v-if="aiBindingVisible"
      :open="aiBindingVisible"
      @close="aiBindingVisible = false"
    />
  </div>
</template>

<style scoped>
.app-shell {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
  background: var(--rm-bg);
}

.shell-header {
  flex-shrink: 0;
  background: var(--rm-surface);
  border-bottom: 1px solid var(--rm-border);
  padding: 0 40px;
}

.shell-header-main {
  display: flex;
  align-items: center;
  gap: 22px;
  min-height: 72px;
  max-width: 1320px;
  margin: 0 auto;
}

.shell-brand {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-shrink: 0;
}

.brand-mark {
  width: 30px;
  height: 30px;
  border-radius: 9px;
  background: linear-gradient(145deg, #3b82f6, #2563eb 58%, #1e40af);
  color: #ffffff;
  display: grid;
  place-items: center;
  font-size: 13px;
  font-weight: 800;
  line-height: 1;
  box-shadow: 0 6px 14px rgba(37, 99, 235, 0.2);
}

.brand-word {
  color: var(--rm-text-strong);
  font-size: 16px;
  font-weight: 750;
  letter-spacing: -0.02em;
}

.shell-divider {
  width: 1px;
  height: 26px;
  background: var(--rm-border);
  flex-shrink: 0;
}

.shell-title-area {
  flex: 1;
  min-width: 0;
  display: grid;
  grid-template-columns: minmax(0, auto) minmax(0, 1fr);
  column-gap: 9px;
  align-items: center;
}

.shell-back {
  grid-column: 1;
  grid-row: 1;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 28px;
  padding: 0 8px;
  border-radius: var(--rm-radius);
  background: var(--rm-surface-subtle);
  color: var(--rm-text-secondary);
  font-size: 12px;
  font-weight: 600;
  line-height: 1;
  text-decoration: none;
  transition: background-color 0.15s ease, color 0.15s ease;
}

.shell-back:hover {
  background: var(--rm-primary-soft);
  color: var(--rm-primary-strong);
}

.shell-back:focus-visible {
  outline: 2px solid var(--rm-primary-soft-strong);
  outline-offset: 1px;
}

.back-arrow {
  font-size: 13px;
  line-height: 1;
}

.shell-title {
  grid-column: 1 / -1;
  grid-row: 1;
  margin: 0;
  overflow: hidden;
  color: var(--rm-text-strong);
  font-size: 19px;
  font-weight: 750;
  letter-spacing: -0.025em;
  line-height: 1.3;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.shell-title-area.has-back .shell-title,
.shell-title-area.has-back .shell-context {
  grid-column: 2;
}

.shell-context {
  grid-column: 1 / -1;
  grid-row: 2;
  margin: 2px 0 0;
  color: var(--rm-text-secondary);
  font-size: 11.5px;
  line-height: 1.45;
}

.shell-actions {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  gap: 8px;
}

.shell-account {
  flex-shrink: 0;
}

.account-trigger {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  height: 34px;
  padding: 3px 7px 3px 4px;
  border: 1px solid transparent;
  border-radius: var(--rm-radius);
  background: transparent;
  color: var(--rm-text);
  cursor: pointer;
  font-size: 12px;
}

.account-trigger:hover,
.account-trigger:focus-visible {
  border-color: var(--rm-border);
  background: var(--rm-surface-subtle);
  outline: none;
}

.account-avatar {
  width: 27px;
  height: 27px;
  border-radius: 50%;
  display: grid;
  place-items: center;
  background: var(--rm-primary-soft);
  color: var(--rm-primary-strong);
  font-size: 11px;
  font-weight: 750;
  line-height: 1;
}

.account-name {
  max-width: 128px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 600;
}

.account-caret {
  color: var(--rm-text-muted);
  font-size: 9px;
  line-height: 1;
}

.account-menu {
  max-width: calc(100vw - 24px);
}

.account-menu :deep(.account-info) {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  height: auto;
  padding: 7px 9px;
  cursor: default;
}

.account-info-name {
  max-width: 200px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--rm-text-strong);
  font-size: 12px;
  font-weight: 650;
  line-height: 1.4;
}

.account-info-email {
  max-width: 200px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--rm-text-muted);
  font-size: 11px;
  line-height: 1.4;
}

.shell-body {
  flex: 1;
  width: 100%;
  max-width: 1320px;
  margin: 0 auto;
  padding: 28px 40px 56px;
  box-sizing: border-box;
}

@media (max-width: 900px) {
  .shell-header {
    padding: 0 20px;
  }

  .shell-body {
    padding: 22px 20px 44px;
  }
}

@media (max-width: 768px) {
  .shell-header {
    padding: 0 16px;
  }

  .shell-header-main {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr) auto;
    grid-template-areas:
      "brand . account"
      "title title title"
      "actions actions actions";
    align-items: center;
    gap: 8px 10px;
    min-height: 0;
    padding: 10px 0;
  }

  .shell-brand {
    grid-area: brand;
  }

  .shell-divider {
    display: none;
  }

  .shell-title-area {
    grid-area: title;
    width: 100%;
    column-gap: 7px;
  }

  .shell-title {
    font-size: 18px;
  }

  .shell-context {
    font-size: 11.5px;
  }

  .shell-actions {
    grid-area: actions;
    display: flex;
    justify-content: flex-start;
    width: 100%;
  }

  .shell-account {
    grid-area: account;
    justify-self: end;
  }

  .account-name {
    display: none;
  }

  .account-trigger {
    padding: 3px;
  }

  .shell-body {
    padding: 16px 12px 36px;
  }
}

@media (max-width: 480px) {
  .brand-word {
    font-size: 15px;
  }

  .shell-title {
    font-size: 17px;
  }
}
</style>
