import { createApp } from "vue"
import { createPinia } from "pinia"
import { ElAlert, ElCard, ElConfigProvider } from "element-plus"
import "element-plus/es/components/alert/style/css"
import "element-plus/es/components/card/style/css"
import "element-plus/es/components/config-provider/style/css"

import App from "./App.vue"
import { router } from "./router"
import "./style.css"

const app = createApp(App)
app.use(createPinia())
app.use(router)
app.use(ElConfigProvider)
app.use(ElCard)
app.use(ElAlert)
app.mount("#app")
