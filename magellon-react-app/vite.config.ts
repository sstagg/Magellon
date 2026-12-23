import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Backend that `pnpm dev` forwards API calls to. Default: a CoreService on
// this machine. To work on a laptop against the server's test copy:
//   ssh -L 18000:localhost:18000 <you>@<server>
//   MAGELLON_API_TARGET=http://localhost:18000 pnpm dev
const API_TARGET = process.env.MAGELLON_API_TARGET || 'http://localhost:8000'

export default defineConfig({
  plugins: [react()],
  test: {
    environment: 'happy-dom',
    setupFiles: ['./src/__tests__/setup.ts'],
  },
  server: {
    port: 8080,
    // Mirror nginx.conf: the app calls the backend with relative paths, so
    // `npm run dev` forwards the same routes to the local CoreService.
    proxy: {
      '/socket.io': { target: API_TARGET, ws: true },
      '^/web/ws/': { target: API_TARGET, ws: true },
      '^/(health|db|export|image|web|graphs|io|pipelines|artifacts|auth|plugins|cancellation|admin|deployment|dispatch|particle-picking|system|graphql|docs|redoc|openapi\\.json)(/|$)': {
        target: API_TARGET,
      },
    },
  },
  define: {
    global: 'globalThis',
    'process.env': {}   // THIS FIXES THE ERROR
  },
  optimizeDeps: {
    include: ['socket.io-client'],
    esbuildOptions: {
      define: {
        global: 'globalThis',
      },
    },
  },
  build: {
    commonjsOptions: {
      transformMixedEsModules: true,
    },
  },
})
