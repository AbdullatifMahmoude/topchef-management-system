import path from "node:path";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const API_PROXY_TARGET = "http://127.0.0.1:8000";

export default defineConfig({
  base: "/ui/",
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
    },
  },
  build: {
    outDir: "../app/frontend/ui",
    emptyOutDir: true,
    target: "es2022",
    sourcemap: false,
  },
  server: {
    port: 5173,
    proxy: {
      "/auth": API_PROXY_TARGET,
      "/health": API_PROXY_TARGET,
      "/orders": { target: API_PROXY_TARGET, ws: true },
      "/menu": API_PROXY_TARGET,
      "/shifts": API_PROXY_TARGET,
      "/settings": API_PROXY_TARGET,
      "/offers": API_PROXY_TARGET,
      "/reports": API_PROXY_TARGET,
      "/customers": API_PROXY_TARGET,
      "/user": API_PROXY_TARGET,
      "/pricing": API_PROXY_TARGET,
      "/comments": API_PROXY_TARGET,
    },
  },
});
