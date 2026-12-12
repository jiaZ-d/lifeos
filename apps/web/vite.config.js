import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// LIFEOS_API_TARGET 可指向另一个后端实例（例如隔离的验收实例），默认仍是本机 8000
const apiTarget = process.env.LIFEOS_API_TARGET || 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [react()],
  // 大依赖分包：echarts / vditor / markdown 库各自独立，首屏只加载 react 主包
  build: {
    // 不清空输出目录：旧 hash 文件保留，已打开的旧页签在重建后仍能懒加载路由分包
    emptyOutDir: false,
    rollupOptions: {
      output: {
        manualChunks: {
          react: ['react', 'react-dom', 'react-router-dom'],
          echarts: ['echarts'],
          markdown: ['marked', 'dompurify'],
          vditor: ['vditor'],
        },
      },
    },
  },
  server: {
    port: 5173,
    proxy: {
      '/api': { target: apiTarget, changeOrigin: true },
    },
  },
})
