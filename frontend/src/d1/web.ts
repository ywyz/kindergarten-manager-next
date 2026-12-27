/**
 * P2a browser entry: the SAME App.vue, assembled in explicit web runtime.
 *
 * - No pywebview / local bridge, no X-App-Session token, no local API, no
 *   file dialogs, no update or maintenance capability (see runtime.ts).
 * - The synthetic identity comes only from the same-origin fixed server
 *   boundary (GET /api/web/session); the page renders a limited identity
 *   workbench, never the local business pages.
 * - This file is NOT part of the desktop build (vite.d1.config.ts is only
 *   d1.html); it is served separately for the synthetic browser entry.
 */
import { createApp } from 'vue'
import ElementPlus from 'element-plus'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import 'element-plus/dist/index.css'
import 'element-plus/theme-chalk/dark/css-vars.css'
import './theme.css'
import App from './App.vue'
import { installRuntime } from './runtime'

installRuntime('web')

const app = createApp(App)
app.use(ElementPlus, { locale: zhCn })
app.mount('#app')
