import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    // Dev-режим: API проксируется на локальный Django (python manage.py runserver).
    // В Docker Compose SPA и API обслуживает один Nginx :9393, прокси не нужен.
    proxy: {
      "/api": "http://127.0.0.1:8000",
      "/health": "http://127.0.0.1:8000",
    },
  },
});
