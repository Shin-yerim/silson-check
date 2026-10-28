import { defineConfig } from 'vite';
import { svelte } from '@sveltejs/vite-plugin-svelte';

// /api 요청은 FastAPI 서버(uvicorn api.main:app --port 8000)로 넘겨요. 화면과 서버가 같은 주소처럼 보여서 CORS 설정이 필요 없어요.
export default defineConfig({
  plugins: [svelte()],
  server: {
    port: 5173,
    proxy: { '/api': 'http://127.0.0.1:8000' },
  },
});
