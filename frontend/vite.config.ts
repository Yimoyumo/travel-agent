import { fileURLToPath, URL } from 'node:url';
import vue from '@vitejs/plugin-vue';
import { NaiveUiResolver } from 'unplugin-vue-components/resolvers';
import Components from 'unplugin-vue-components/vite';
import { defineConfig } from 'vite';

const SPA_PAGE_PATHS = [
  /^\/trips\/?$/,
  /^\/trips\/[^/]+(\/(agents|approval|package))?\/?$/,
  /^\/tools\/?$/,
];

function spaBypass(req: { url?: string; headers: Record<string, string | string[] | undefined> }): string | undefined {
  const accept = req.headers.accept;
  const acceptsHtml = typeof accept === 'string' && accept.includes('text/html');
  if (!acceptsHtml) return undefined;
  const path = (req.url ?? '').split('?')[0];
  if (SPA_PAGE_PATHS.some((pattern) => pattern.test(path))) {
    return '/index.html';
  }
  return undefined;
}

export default defineConfig({
  plugins: [
    vue(),
    Components({
      resolvers: [NaiveUiResolver()],
      dts: 'src/components.d.ts',
    }),
  ],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    port: 5173,
    proxy: {
      '/trips': {
        target: 'http://127.0.0.1:8000',
        bypass: spaBypass,
      },
      '/tools': {
        target: 'http://127.0.0.1:8000',
        bypass: spaBypass,
      },
      '/health': 'http://127.0.0.1:8000',
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
  },
});
