import { createApp } from "vue"
import { createPinia } from "pinia"
import {
  ElAlert,
  ElButton,
  ElCard,
  ElConfigProvider,
  ElDialog,
  ElDropdown,
  ElDropdownItem,
  ElDropdownMenu,
  ElForm,
  ElFormItem,
  ElInput,
  ElPagination,
} from "element-plus"
import "element-plus/es/components/alert/style/css"
import "element-plus/es/components/button/style/css"
import "element-plus/es/components/card/style/css"
import "element-plus/es/components/config-provider/style/css"
import "element-plus/es/components/dialog/style/css"
import "element-plus/es/components/dropdown/style/css"
import "element-plus/es/components/dropdown-item/style/css"
import "element-plus/es/components/dropdown-menu/style/css"
import "element-plus/es/components/form/style/css"
import "element-plus/es/components/form-item/style/css"
import "element-plus/es/components/input/style/css"
// ElMessage 为函数式调用组件（AppShell 退出失败提示），无组件注册，仅需样式
import "element-plus/es/components/message/style/css"
import "element-plus/es/components/pagination/style/css"

import App from "./App.vue"
import { router } from "./router"
import "./style.css"

const app = createApp(App)
app.use(createPinia())
app.use(router)
app.use(ElConfigProvider)
app.use(ElCard)
app.use(ElAlert)
app.use(ElButton)
app.use(ElDialog)
app.use(ElDropdown)
app.use(ElDropdownMenu)
app.use(ElDropdownItem)
app.use(ElForm)
app.use(ElFormItem)
app.use(ElInput)
app.use(ElPagination)
app.mount("#app")
