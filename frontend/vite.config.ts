import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

// The studio is served by the Python app under /static/. The build goes straight into the
// package so `pip install` ships a working UI without Node.
export default defineConfig({
  base: "/static/",
  plugins: [react()],
  build: {
    outDir: "../src/architekt/static",
    emptyOutDir: true,
    assetsDir: "assets",
    sourcemap: false,
    chunkSizeWarningLimit: 900,
  },
  server: {
    proxy: { "/v1": "http://127.0.0.1:8750" },
  },
  test: {
    environment: "node",
    include: ["tests/**/*.test.ts"],
  },
});
