<script setup lang="ts">
/**
 * 公共应用外壳（D2-B3-A）
 *
 * 职责边界：
 *   - 只提供「页头骨架 + 页面主体」的公共结构：标题、可选返回入口、可选上下文/操作
 *     插槽、固定右侧账号区域；不写死任何业务页面的标题与上下文；
 *   - 用户信息一律来自 Auth Store（requiresAuth 守卫保证到达本组件时已登录），不硬编码；
 *   - 账号菜单 click 触发（触屏可用）：隐私说明复用共享 PrivacyDialog，
 *     退出登录转调 Auth Store 的 logout——失败时 Store 保留登录态，本组件只提示、不清用户、不跳转；
 *   - 计划切换器、全局任务提示、业务上下文 Store 均不在本组件实现（B3 决策，
 *     后续页面经 context/actions 插槽自行扩展页头内容）。
 */
import { computed, ref } from "vue"
import { useRouter } from "vue-router"
import { ElMessage } from "element-plus"
import { useAuthStore } from "../stores/auth"
import PrivacyDialog from "./PrivacyDialog.vue"

const props = defineProps<{
  /** 页面标题（过长自动截断，不换行） */
  title: string
  /** 可选返回目标路由；传入时显示返回入口，未传入不显示 */
  backTo?: string
}>()

const router = useRouter()
const auth = useAuthStore()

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
  } else if (command === "logout") {
    void handleLogout()
  }
}
</script>

<template>
  <div class="app-shell">
    <header class="shell-header">
      <div class="shell-header-main">
        <div class="shell-title-area">
          <div class="shell-title-row">
            <router-link v-if="props.backTo" :to="props.backTo" class="shell-back">← 返回</router-link>
            <h1 class="shell-title">{{ props.title }}</h1>
          </div>
          <div
            v-if="$slots.context"
            class="shell-context"
            :class="{ 'shell-context-aligned': props.backTo !== undefined }"
          >
            <slot name="context" />
          </div>
        </div>

        <div v-if="$slots.actions" class="shell-actions">
          <slot name="actions" />
        </div>

        <el-dropdown class="shell-account" trigger="click" placement="bottom-end" @command="handleCommand">
          <button type="button" class="account-trigger">
            <span class="account-name">{{ displayName }}</span>
            <span class="account-caret">▾</span>
          </button>
          <template #dropdown>
            <el-dropdown-menu class="account-menu">
              <el-dropdown-item disabled class="account-info">
                <div class="account-info-name">{{ displayName }}</div>
                <div class="account-info-email" :title="auth.user?.email ?? ''">{{ auth.user?.email ?? "" }}</div>
              </el-dropdown-item>
              <el-dropdown-item divided command="privacy">隐私说明</el-dropdown-item>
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
  </div>
</template>

<style scoped>
.app-shell {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
}

.shell-header {
  flex-shrink: 0;
  background: #eaf2ff;
  border-bottom: 1px solid #e5e7eb;
  padding: 0 16px;
}

.shell-header-main {
  display: flex;
  align-items: center;
  gap: 12px;
  min-height: 56px;
  /* 与主体同样的内容上限：>1200px 时页头标题与页面内容左缘对齐 */
  max-width: 1200px;
  margin: 0 auto;
}

.shell-title-area {
  flex: 1;
  min-width: 0;
}

.shell-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

/* 返回按钮：全站统一浅蓝轻量按钮（仅带 backTo 的页面渲染） */
.shell-back {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  padding: 4px 10px;
  border-radius: 6px;
  background: #eaf2ff;
  color: #2875df;
  font-size: 13px;
  line-height: 20px;
  text-decoration: none;
  transition: background-color 0.15s ease;
}

.shell-back:hover {
  background: #d8e8ff;
  color: #2875df;
}

.shell-back:focus-visible {
  outline: 2px solid #2875df;
  outline-offset: 1px;
}

.shell-title {
  margin: 0;
  font-size: 24px;
  font-weight: 700;
  color: #111827;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.shell-context {
  margin: 2px 0 8px;
  font-size: 12px;
  color: #5b6b82;
  line-height: 1.5;
}

/* 有返回按钮时，辅助说明左缘对齐主标题：
   偏移 = 返回按钮实测宽度（文字 41.9167 + 左右各 10px 内边距）+ 标题行 8px 间距。
   无返回按钮（计划列表 / 工作台内嵌视图）不加偏移，保持原有左对齐。 */
.shell-context-aligned {
  padding-left: 69.9167px;
}

.shell-actions {
  flex-shrink: 0;
}

.shell-account {
  flex-shrink: 0;
}

.account-trigger {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 8px;
  border: none;
  border-radius: 4px;
  background: transparent;
  cursor: pointer;
  font-size: 14px;
  color: #374151;
}

.account-trigger:hover,
.account-trigger:focus-visible {
  background: #f3f4f6;
}

.account-name {
  max-width: 140px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.account-caret {
  font-size: 10px;
  color: #9ca3af;
}

/* 账号菜单（teleport 到 body，scoped 属性随元素保留，样式仍生效）：
   bottom-end 使菜单右缘锚定触发器右缘（触发器必在视口内），避免 popper 自由定位溢出；
   max-width 兜底约束菜单不超过视口，杜绝窄屏（375px）页面横向滚动 */
.account-menu {
  max-width: calc(100vw - 24px);
}

/* 用户信息头（disabled 菜单项仅作展示，不可点击）：EP 菜单项默认 flex 行布局
   会把名称与邮箱挤成一行并叠加撑宽菜单，这里改为纵向排列。
   注意：el-dropdown-item 的根 li 不继承本组件 scoped 属性（实测），
   须经有 scoped 属性的 .account-menu 用 :deep() 穿透才能命中 */
.account-menu :deep(.account-info) {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  cursor: default;
}

.account-info-name {
  max-width: 200px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  font-weight: 600;
  color: #374151;
}

.account-info-email {
  max-width: 200px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
}

.shell-body {
  flex: 1;
  width: 100%;
  /* Day 1：由 892px 放宽到 1200px，给房源六页签与后续比较矩阵留出空间；
     断点与页面网格仍按 ≤768 / 769–1200 / >1200 三档 */
  max-width: 1200px;
  margin: 0 auto;
  padding: 24px 16px 48px;
  box-sizing: border-box;
}

@media (max-width: 480px) {
  .shell-header {
    padding: 0 12px;
  }

  .shell-header-main {
    gap: 8px;
    min-height: 52px;
  }

  .account-name {
    max-width: 96px;
  }

  .account-info-name {
    max-width: 160px;
  }

  .account-info-email {
    max-width: 160px;
  }

  .shell-body {
    padding: 16px 12px 40px;
  }
}
</style>
