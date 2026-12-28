import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/scan':     'http://localhost:8000',
      '/screener': 'http://localhost:8000',
      '/health':   'http://localhost:8000',
      '/db':       'http://localhost:8000',
      '/orders':   'http://localhost:8000',
      '/portfolio':'http://localhost:8000',
      '/risk':     'http://localhost:8000',
      '/picks':    'http://localhost:8000',
      '/top50':    'http://localhost:8000',
      '/trade-research': 'http://localhost:8000',
      '/performance': 'http://localhost:8000',
      '/overview': 'http://localhost:8000',
      '/weekly':   'http://localhost:8000',
      '/radar':    'http://localhost:8000',
      '/backtest': 'http://localhost:8000',
      '/dip':      'http://localhost:8000',
      '/rankings': 'http://localhost:8000',
      '/auth':     'http://localhost:8000',
    },
  },
})
