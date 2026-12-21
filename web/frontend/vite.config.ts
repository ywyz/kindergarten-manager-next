import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// P2 试用只提供构建产物；本地预览仅绑定独立回环端口，不配置任何开发代理。
export default defineConfig({
  plugins: [vue()],
  server: {
    host: '127.0.0.1',
    port: 5180,
    strictPort: true,
  },
  preview: {
    host: '127.0.0.1',
    port: 5180,
    strictPort: true,
  },
})
