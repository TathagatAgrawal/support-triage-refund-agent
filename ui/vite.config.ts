import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// The API runs separately (`uv run triage serve --date 2026-12-01`); `/api/*` is proxied to it so
// the browser sees one origin. Override the target with TRIAGE_API_URL.
const apiTarget = process.env.TRIAGE_API_URL ?? 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/api': { target: apiTarget, changeOrigin: true, rewrite: (path) => path.replace(/^\/api/, '') },
    },
  },
})
