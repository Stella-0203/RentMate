<script setup lang="ts">
/**
 * 会话初始化失败页（Day 1 全局错误基础）
 *
 * 路由守卫在受保护页面初始化 GET /auth/me 遇到网络等非 401 错误时导航到此页，
 * 避免白屏。重试成功后按登录态回到原地址或登录页；redirect 仅接受站内路径。
 */
import { computed, ref } from "vue"
import { useRoute, useRouter } from "vue-router"
import { useAuthStore } from "../stores/auth"
import { describeApiError } from "../utils/errors"

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const retrying = ref(false)
const errorMessage = ref<string | null>(null)

const redirectTarget = computed(() => {
  const raw = route.query.redirect
  if (typeof raw === "string" && raw.startsWith("/") && !raw.startsWith("//") && !raw.includes("://")) {
    return raw
  }
  return "/plans"
})

async function retry(): Promise<void> {
  if (retrying.value) {
    return
  }
  retrying.value = true
  errorMessage.value = null
  try {
    await auth.ensureInitialized()
    if (auth.isAuthenticated) {
      await router.replace(redirectTarget.value)
      return
    }
    await router.replace({ path: "/auth", query: { redirect: redirectTarget.value } })
  } catch (error) {
    errorMessage.value = describeApiError(error)
  } finally {
    retrying.value = false
  }
}
</script>

<template>
  <main class="standalone-page">
    <div class="rm-panel unavailable-panel">
      <h1 class="unavailable-title">暂时无法连接服务</h1>
      <p class="unavailable-hint">
        页面需要先确认登录状态，但当前无法连接服务器。请检查网络后重试。
      </p>
      <el-alert
        v-if="errorMessage !== null"
        type="error"
        :title="errorMessage"
        :closable="false"
        show-icon
        class="unavailable-alert"
      />
      <div class="unavailable-actions">
        <el-button type="primary" class="rm-brand-btn" :loading="retrying" @click="retry">
          重试
        </el-button>
        <el-button @click="router.replace('/auth')">前往登录</el-button>
      </div>
    </div>
  </main>
</template>

<style scoped>
.standalone-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px 16px;
  box-sizing: border-box;
  background: var(--rm-bg);
}

.unavailable-panel {
  width: 100%;
  max-width: 480px;
  text-align: center;
}

.unavailable-title {
  margin: 0 0 8px;
  font-size: 20px;
  font-weight: 700;
  color: var(--rm-text-strong);
}

.unavailable-hint {
  margin: 0 0 16px;
  font-size: 13px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.unavailable-alert {
  margin-bottom: 16px;
  text-align: left;
}

.unavailable-actions {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  flex-wrap: wrap;
}
</style>
