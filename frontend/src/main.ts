import { createApp } from "vue"
import { createPinia } from "pinia"
import {
  ElAlert,
  ElButton,
  ElCard,
  ElCheckbox,
  ElConfigProvider,
  ElDialog,
  ElDrawer,
  ElDropdown,
  ElDropdownItem,
  ElDropdownMenu,
  ElForm,
  ElFormItem,
  ElInput,
  ElOption,
  ElPagination,
  ElRadio,
  ElRadioButton,
  ElRadioGroup,
  ElSelect,
} from "element-plus"
import "element-plus/es/components/alert/style/css"
import "element-plus/es/components/button/style/css"
import "element-plus/es/components/card/style/css"
import "element-plus/es/components/checkbox/style/css"
import "element-plus/es/components/config-provider/style/css"
import "element-plus/es/components/dialog/style/css"
import "element-plus/es/components/drawer/style/css"
import "element-plus/es/components/dropdown/style/css"
import "element-plus/es/components/dropdown-item/style/css"
import "element-plus/es/components/dropdown-menu/style/css"
import "element-plus/es/components/form/style/css"
import "element-plus/es/components/form-item/style/css"
import "element-plus/es/components/input/style/css"
// ElMessage 为函数式调用组件（AppShell 退出失败提示），无组件注册，仅需样式
import "element-plus/es/components/message/style/css"
// ElMessageBox 同为函数式服务（工作台弹窗取消确认），无组件注册，仅需样式
import "element-plus/es/components/message-box/style/css"
import "element-plus/es/components/option/style/css"
import "element-plus/es/components/pagination/style/css"
import "element-plus/es/components/radio/style/css"
import "element-plus/es/components/radio-button/style/css"
import "element-plus/es/components/radio-group/style/css"
import "element-plus/es/components/select/style/css"

import App from "./App.vue"
import { router } from "./router"
import { useAuthStore } from "./stores/auth"
import { AUTH_EXPIRED_EVENT } from "./api/session-events"
import "./style.css"

const app = createApp(App)
const pinia = createPinia()
app.use(pinia)
app.use(router)
app.use(ElCard)
app.use(ElCheckbox)
app.use(ElAlert)
app.use(ElButton)
app.use(ElDialog)
app.use(ElDrawer)
app.use(ElDropdown)
app.use(ElDropdownMenu)
app.use(ElDropdownItem)
app.use(ElForm)
app.use(ElFormItem)
app.use(ElInput)
app.use(ElOption)
app.use(ElPagination)
app.use(ElRadio)
app.use(ElRadioButton)
app.use(ElRadioGroup)
app.use(ElSelect)

/* 会话失效统一出口：清空本地登录态 → 回登录页并携带原地址。
   并发 401 只执行一次跳转；已在 /auth 时不重复导航。 */
let redirectingToAuth = false
window.addEventListener(AUTH_EXPIRED_EVENT, () => {
  const auth = useAuthStore(pinia)
  auth.markSessionExpired()
  const current = router.currentRoute.value
  if (current.path === "/auth" || redirectingToAuth) {
    return
  }
  redirectingToAuth = true
  void (async () => {
    try {
      await router.replace({ path: "/auth", query: { redirect: current.fullPath } })
    } catch {
      // 导航被后续操作取消/重复时忽略；登录页仍会由守卫兜底
    } finally {
      redirectingToAuth = false
    }
  })()
})

app.mount("#app")
