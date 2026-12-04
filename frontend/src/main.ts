import { createApp } from "vue"
import { createPinia } from "pinia"
import {
  ElAlert,
  ElButton,
  ElCard,
  ElConfigProvider,
  ElDialog,
  ElOption,
  ElPagination,
  ElSelect,
  ElTable,
  ElTableColumn,
  ElTag,
} from "element-plus"
import "element-plus/es/components/alert/style/css"
import "element-plus/es/components/button/style/css"
import "element-plus/es/components/card/style/css"
import "element-plus/es/components/config-provider/style/css"
import "element-plus/es/components/dialog/style/css"
import "element-plus/es/components/option/style/css"
import "element-plus/es/components/pagination/style/css"
import "element-plus/es/components/select/style/css"
import "element-plus/es/components/table/style/css"
import "element-plus/es/components/table-column/style/css"
import "element-plus/es/components/tag/style/css"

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
app.use(ElOption)
app.use(ElPagination)
app.use(ElSelect)
app.use(ElTable)
app.use(ElTableColumn)
app.use(ElTag)
app.mount("#app")
