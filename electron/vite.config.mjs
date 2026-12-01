import { defineConfig } from 'vite';
import { fileURLToPath } from 'node:url';

export default defineConfig({
  root: fileURLToPath(new URL('./renderer/', import.meta.url)),
  base: './',
  build: { outDir: fileURLToPath(new URL('./ui-dist/', import.meta.url)), emptyOutDir: true,
    rollupOptions:{input:{app:fileURLToPath(new URL('./renderer/index.html',import.meta.url)),
      rtc:fileURLToPath(new URL('./renderer/rtc.html',import.meta.url))}}},
});
