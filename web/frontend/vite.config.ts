import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

const webProxy = {
  '/api/web/': {
    target: 'http://127.0.0.1:8018',
    changeOrigin: false,
  },
}

export default defineConfig({
  plugins: [vue()],
  server: {
    host: '127.0.0.1',
    port: 5178,
    strictPort: true,
    proxy: webProxy,
  },
  preview: {
    host: '127.0.0.1',
    port: 5178,
    strictPort: true,
    proxy: webProxy,
  },
})
