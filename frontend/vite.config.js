import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';
import { resolveApiTarget } from './src/services/apiProxyTarget.js';

const frontendDir = dirname(fileURLToPath(import.meta.url));
const apiTarget = resolveApiTarget();

function fastApiPreviewAlias() {
  return {
    name: 'fastapi-preview-static-alias',
    configurePreviewServer(server) {
      server.middlewares.use((request, _response, next) => {
        if (request.url?.startsWith('/static/assets/')) {
          request.url = request.url.replace('/static/assets/', '/assets/');
        }
        next();
      });
    },
  };
}

export default defineConfig(({ command }) => ({
  root: resolve(frontendDir, 'src'),
  base: command === 'build' ? '/static/' : '/',
  plugins: [react(), fastApiPreviewAlias()],
  server: {
    host: '0.0.0.0',
    proxy: {
      '/api': { target: apiTarget, changeOrigin: true },
      '/route': { target: apiTarget, changeOrigin: true },
    },
  },
  build: {
    outDir: resolve(frontendDir, 'build'),
    assetsDir: 'assets',
    emptyOutDir: false,
  },
}));
