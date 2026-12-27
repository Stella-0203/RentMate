<script setup lang="ts">
/**
 * 登录与注册页（D2-B1）
 *
 * 职责边界：
 *   - 只做页面交互与错误呈现：认证动作全部转调 Auth Store（ensureInitialized/login/register），
 *     不在页面内实现认证逻辑，不直接操作 sessionStorage，不维护第二套登录状态；
 *   - redirect 仅接受站内相对路径（以 "/" 开头、非 "//"、不含 "://"），拒绝外部 URL；
 *   - 登录成功后：合法 redirect 优先；无 redirect 时管理员进入 /admin，其他用户保持 /plans；
 *   - 注册 422 的 details（[{field, issue}]）尽量映射为对应表单字段错误，
 *     无法映射的保留在错误提示区，不吞错误；
 *   - Mock 演示提示只描述开发演示环境的登录规则，不代表真实生产环境认证；
 *     认证接口配置为真实后端（VITE_REAL_API 命中）时隐藏该提示，避免误导。
 */
import { computed, reactive, ref } from "vue"
import { useRoute, useRouter } from "vue-router"
import { ElMessage } from "element-plus"
import type { FormInstance, FormRules } from "element-plus"
import { useAuthStore } from "../../stores/auth"
import { ApiClientError } from "../../api/client"
import { shouldUseRealApi } from "../../api/endpoint-mode"
import { getDevDemoAccount } from "../../api/mock-adapter"
import { useMock } from "../../config"
import { resolvePostAuthPath, sanitizeRedirectTarget } from "../../utils/post-auth"
import PrivacyDialog from "../../components/PrivacyDialog.vue"

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

/** 认证接口是否走真实后端（混合 / 全真实模式）：决定是否展示 Mock 演示提示 */
const loginViaRealApi = shouldUseRealApi("POST", "/auth/login")
const registerViaRealApi = shouldUseRealApi("POST", "/auth/register")

/** 开发演示账号文案与填充值来自适配器：正式构建返回 null，不进入产物 */
const demoAccount = getDevDemoAccount()

/** 管理员测试身份仅在开发 + Mock + 显式环境变量下展示；凭据不写入源码 */
const devAdminEmail =
  import.meta.env.DEV && typeof import.meta.env.VITE_DEV_ADMIN_EMAIL === "string"
    ? import.meta.env.VITE_DEV_ADMIN_EMAIL.trim()
    : ""
const devAdminPassword =
  import.meta.env.DEV && typeof import.meta.env.VITE_DEV_ADMIN_PASSWORD === "string"
    ? import.meta.env.VITE_DEV_ADMIN_PASSWORD
    : ""
const showAdminTestAccount =
  useMock && devAdminEmail !== "" && devAdminPassword !== ""

const mode = ref<"login" | "register">("login")
const privacyVisible = ref(false)

/* ---------------------------------------------------------------------------
 * redirect 解析：仅站内相对路径
 * ------------------------------------------------------------------------- */

const redirectTarget = computed<string | null>(() =>
  sanitizeRedirectTarget(route.query.redirect),
)

async function goAfterAuth(): Promise<void> {
  await router.replace(resolvePostAuthPath(auth.user?.role, redirectTarget.value))
}

/* ---------------------------------------------------------------------------
 * 登录表单
 * ------------------------------------------------------------------------- */

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/

const loginFormRef = ref<FormInstance>()
const loginForm = reactive({ email: "", password: "" })
const loginSubmitting = ref(false)
const loginError = ref<string | null>(null)

const loginRules: FormRules = {
  email: [
    { required: true, message: "请输入邮箱" },
    { pattern: EMAIL_RE, message: "邮箱格式不正确" },
  ],
  password: [{ required: true, message: "请输入密码" }],
}

async function handleLogin(): Promise<void> {
  clearServerErrors()
  if (!(await validateForm(loginFormRef.value))) {
    return
  }
  loginError.value = null
  loginSubmitting.value = true
  try {
    await auth.login(loginForm.email, loginForm.password)
    ElMessage.success("登录成功")
    await goAfterAuth()
  } catch (error) {
    loginError.value =
      error instanceof ApiClientError && error.kind === "http" && error.status === 401
        ? "邮箱或密码不正确，请检查后重试。"
        : describeError(error)
  } finally {
    loginSubmitting.value = false
  }
}

function fillDemoAccount(): void {
  if (demoAccount === null) {
    return
  }
  // Mock 演示规则：邮箱为 fixture 用户，密码任意非空（见登录提示）
  loginForm.email = demoAccount.email
  loginForm.password = demoAccount.password
}

function fillAdminTestAccount(): void {
  // 仅开发 Mock：凭据来自 VITE_DEV_ADMIN_EMAIL / VITE_DEV_ADMIN_PASSWORD
  loginForm.email = devAdminEmail
  loginForm.password = devAdminPassword
}

/* ---------------------------------------------------------------------------
 * 注册表单
 * ------------------------------------------------------------------------- */

const registerFormRef = ref<FormInstance>()
const registerForm = reactive({ email: "", displayName: "", password: "", confirmPassword: "" })
const registerSubmitting = ref(false)
const registerError = ref<string | null>(null)
/** 服务端 422 字段级错误（键 = 表单 prop；由 el-form-item 的 error 展示） */
const serverErrors = reactive<Record<string, string>>({})

const registerRules: FormRules = {
  email: [
    { required: true, message: "请输入邮箱" },
    { pattern: EMAIL_RE, message: "邮箱格式不正确" },
  ],
  displayName: [
    { required: true, message: "请输入昵称" },
    { max: 40, message: "昵称不能超过 40 个字符" },
  ],
  password: [
    { required: true, message: "请输入密码" },
    { min: 8, message: "密码长度至少 8 位" },
  ],
  confirmPassword: [
    { required: true, message: "请再次输入密码" },
    {
      validator: (rule, value, callback) => {
        if (typeof value !== "string" || value === "") {
          callback(new Error("请再次输入密码"))
        } else if (value !== registerForm.password) {
          callback(new Error("两次输入的密码不一致"))
        } else {
          callback()
        }
      },
    },
  ],
}

/** 服务端字段名/问题码 → 表单提示（与 Mock 注册校验的 422 details 对齐） */
const FIELD_LABELS: Record<string, string> = { email: "邮箱", password: "密码", display_name: "昵称" }
const FORM_PROP_ALIASES: Record<string, string> = { display_name: "displayName" }
const ISSUE_TEXTS: Record<string, string> = {
  required: "为必填项",
  format: "格式不正确",
  min_length: "长度不足（至少 8 位）",
  max_length: "长度超出限制（最多 40 字）",
  duplicate: "已被注册",
}

function applyServerFieldErrors(details: unknown): void {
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
    const prop = FORM_PROP_ALIASES[field] ?? field
    const issueText = ISSUE_TEXTS[issue] ?? "校验未通过"
    serverErrors[prop] = `${FIELD_LABELS[field] ?? field}${issueText}`
  }
}

function clearServerErrors(): void {
  for (const key of Object.keys(serverErrors)) {
    delete serverErrors[key]
  }
}

async function handleRegister(): Promise<void> {
  clearServerErrors()
  if (!(await validateForm(registerFormRef.value))) {
    return
  }
  registerError.value = null
  registerSubmitting.value = true
  try {
    await auth.register(registerForm.email, registerForm.password, registerForm.displayName)
    ElMessage.success("注册成功，已为你登录")
    await goAfterAuth()
  } catch (error) {
    if (error instanceof ApiClientError && error.kind === "http" && error.status === 422) {
      applyServerFieldErrors(error.payload.details)
      registerError.value = error.payload.message
    } else {
      registerError.value = describeError(error)
    }
  } finally {
    registerSubmitting.value = false
  }
}

/* ---------------------------------------------------------------------------
 * 公共
 * ------------------------------------------------------------------------- */

/** Element Plus validate() 在校验失败时 reject（携带字段信息），这里只关心通过与否 */
async function validateForm(form: FormInstance | undefined): Promise<boolean> {
  if (form === undefined) {
    return false
  }
  try {
    await form.validate()
    return true
  } catch {
    return false
  }
}

function describeError(error: unknown): string {
  if (error instanceof ApiClientError) {
    if (error.kind === "network") {
      return "服务暂时不可用，请稍后重试"
    }
    return error.payload.message
  }
  return "操作失败，请稍后重试"
}

/** 底部文字入口切换登录/注册视图；沿用原 Tab 切换语义：切换时清空两类错误 */
function switchMode(target: "login" | "register"): void {
  mode.value = target
  clearServerErrors()
  loginError.value = null
  registerError.value = null
}

const retryingInit = ref(false)

/** 初始化失败（网络等）时的手动重试；失败时横幅保持展示（initError 未清除） */
async function retryInit(): Promise<void> {
  retryingInit.value = true
  try {
    await auth.ensureInitialized()
  } catch {
    // 横幅继续展示真实失败状态，不伪装成功
  } finally {
    retryingInit.value = false
  }
}
</script>

<template>
  <div class="auth-page">
    <el-card class="auth-card">
      <div class="auth-brand">
        <div class="auth-logo" aria-hidden="true">R</div>
        <h1>RentMate</h1>
        <p>租房全流程助手 · 登录后管理你的租房计划</p>
      </div>

      <el-alert
        v-if="auth.initError"
        type="warning"
        :closable="false"
        show-icon
        title="认证状态暂时无法确认（网络异常）"
        class="init-alert"
      >
        <div class="init-retry">
          <span>当前无法核实登录状态，登录/注册可能失败。</span>
          <el-button size="small" :loading="retryingInit" @click="retryInit">重试</el-button>
        </div>
      </el-alert>

      <div v-show="mode === 'login'">
        <el-alert v-if="loginError" type="error" :title="loginError" show-icon class="form-alert" />
        <el-alert v-if="!loginViaRealApi && demoAccount !== null" type="info" :closable="false" class="demo-hint">
          <template #title>
            开发演示登录规则：邮箱 {{ demoAccount?.email }}，密码任意非空字符串。仅适用于 Mock 演示环境，不代表真实生产环境的认证方式。
          </template>
          <div class="demo-actions">
            <el-button link type="primary" size="small" @click="fillDemoAccount">填入演示账号</el-button>
            <el-button
              v-if="showAdminTestAccount"
              link
              type="primary"
              size="small"
              @click="fillAdminTestAccount"
            >
              填入管理员测试账号（仅开发 Mock）
            </el-button>
          </div>
          <p v-if="showAdminTestAccount" class="admin-test-hint">
            管理员测试账号由开发环境变量 VITE_DEV_ADMIN_EMAIL / VITE_DEV_ADMIN_PASSWORD 提供；
            仅用于开发环境验证后台页与演示数据重置，不会进入生产构建，也不会改变普通用户角色。
          </p>
        </el-alert>

        <p class="form-hint">邮箱和密码都是必填项；密码输入框右侧可以切换显示/隐藏。</p>
        <el-form ref="loginFormRef" :model="loginForm" :rules="loginRules" label-position="top">
          <el-form-item label="邮箱" prop="email" :error="serverErrors.email">
            <el-input v-model.trim="loginForm.email" autocomplete="email" placeholder="例如 name@example.com" />
          </el-form-item>
          <el-form-item label="密码" prop="password">
            <el-input
              v-model="loginForm.password"
              type="password"
              show-password
              autocomplete="current-password"
              placeholder="请输入密码"
              @keyup.enter="handleLogin"
            />
          </el-form-item>
          <el-button type="primary" class="submit-button" :loading="loginSubmitting" @click="handleLogin">
            登录
          </el-button>
        </el-form>
        <p class="switch-hint">
          还没有账号？
          <el-button link type="primary" @click="switchMode('register')">立即注册</el-button>
        </p>
      </div>

      <div v-show="mode === 'register'">
        <el-alert v-if="registerError" type="error" :title="registerError" show-icon class="form-alert" />
        <p class="form-hint">昵称会显示在页面右上角；密码至少 8 位，两次输入必须一致。</p>
        <el-form ref="registerFormRef" :model="registerForm" :rules="registerRules" label-position="top">
          <el-form-item label="邮箱" prop="email" :error="serverErrors.email">
            <el-input v-model.trim="registerForm.email" autocomplete="email" placeholder="例如 name@example.com" />
          </el-form-item>
          <el-form-item label="昵称" prop="displayName" :error="serverErrors.displayName">
            <el-input v-model.trim="registerForm.displayName" maxlength="40" show-word-limit placeholder="1-40 个字符" />
          </el-form-item>
          <el-form-item label="密码" prop="password">
            <el-input v-model="registerForm.password" type="password" show-password autocomplete="new-password" placeholder="至少 8 个字符" />
          </el-form-item>
          <el-form-item label="确认密码" prop="confirmPassword">
            <el-input
              v-model="registerForm.confirmPassword"
              type="password"
              show-password
              autocomplete="new-password"
              placeholder="再输入一次密码"
              @keyup.enter="handleRegister"
            />
          </el-form-item>
          <el-button type="primary" class="submit-button" :loading="registerSubmitting" @click="handleRegister">
            注册
          </el-button>
          <p v-if="!registerViaRealApi" class="form-hint">演示环境注册仅建立临时会话：登出后该账号无法再次登录，数据不会长期保存。</p>
        </el-form>
        <p class="switch-hint">
          已有账号？
          <el-button link type="primary" @click="switchMode('login')">立即登录</el-button>
        </p>
      </div>

      <div class="auth-footer">
        <el-button link type="primary" @click="privacyVisible = true">隐私说明</el-button>
      </div>
    </el-card>

    <PrivacyDialog v-model="privacyVisible" />
  </div>
</template>

<style scoped>
.auth-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 32px 20px;
  box-sizing: border-box;
  background: var(--rm-bg);
}

.auth-card {
  width: 100%;
  max-width: 440px;
  border-radius: var(--rm-radius-xl);
  box-shadow: 0 18px 48px rgba(15, 23, 42, 0.08);
}

.auth-card :deep(.el-card__body) {
  padding: 28px;
}

.auth-brand {
  margin-bottom: 18px;
  text-align: left;
}

.auth-logo {
  width: 36px;
  height: 36px;
  margin-bottom: 12px;
  border-radius: 10px;
  background: linear-gradient(145deg, #3b82f6, #2563eb 58%, #1e40af);
  color: #ffffff;
  display: grid;
  place-items: center;
  font-size: 15px;
  font-weight: 800;
  box-shadow: 0 8px 18px rgba(37, 99, 235, 0.2);
}

.auth-brand h1 {
  margin: 0 0 4px;
  color: var(--rm-text-strong);
  font-size: 24px;
  font-weight: 750;
  letter-spacing: -0.03em;
}

.auth-brand p {
  margin: 0;
  color: var(--rm-text-secondary);
  font-size: 12.5px;
}

.init-alert {
  margin-bottom: 12px;
}

.init-retry {
  display: flex;
  align-items: center;
  gap: 8px;
}

.form-alert {
  margin-bottom: 16px;
}

.demo-hint {
  margin-bottom: 16px;
}

.demo-hint :deep(.el-alert__title) {
  font-size: 12px;
  font-weight: 500;
  line-height: 1.6;
}

.demo-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.admin-test-hint {
  margin: 6px 0 0;
  font-size: 12px;
  color: var(--rm-text-secondary);
  line-height: 1.6;
}

.submit-button {
  width: 100%;
  height: 36px;
}

.switch-hint {
  margin: 16px 0 0;
  text-align: center;
  color: var(--rm-text-secondary);
  font-size: 12.5px;
}

.form-hint {
  margin: 12px 0 0;
  font-size: 12px;
  color: var(--rm-text-muted);
  line-height: 1.6;
}

.auth-footer {
  text-align: center;
  margin-top: 4px;
}

@media (max-width: 480px) {
  .auth-page {
    padding: 20px 16px;
  }

  .auth-card :deep(.el-card__body) {
    padding: 22px 18px;
  }

  .auth-brand h1 {
    font-size: 22px;
  }
}
</style>
