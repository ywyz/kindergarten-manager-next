/** D1 (local desktop) frontend entry: separate from the legacy cloud app. */

import { createApp } from 'vue'
import ElementPlus from 'element-plus'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import 'element-plus/dist/index.css'
import 'element-plus/theme-chalk/dark/css-vars.css'
import './theme.css'
import App from './App.vue'
import { installRuntime } from './runtime'

// P2a: the desktop entry declares its runtime explicitly.  Only this mode may
// touch the restricted local pywebview bridge and the per-launch local token.
installRuntime('desktop')

const app = createApp(App)
app.use(ElementPlus, { locale: zhCn })
app.mount('#app')
