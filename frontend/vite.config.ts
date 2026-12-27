import { defineConfig } from "vitest/config"
import vue from "@vitejs/plugin-vue"

export default defineConfig({
  envDir: "..",
  plugins: [vue()],
  build: {
    rollupOptions: {
      output: {
        // Keep framework and utility code separate before esbuild transforms each chunk.
        manualChunks(id) {
          if (/\/node_modules\/(?:@vue\/|vue\/|vue-router\/|pinia\/)/.test(id)) {
            return "framework"
          }
          if (/\/node_modules\/(?:lodash-es|@ctrl\/tinycolor|async-validator|@popperjs\/core)\//.test(id)) {
            return "ui-utils"
          }
        },
      },
    },
  },
  server: {
    port: 5173,
    proxy: {
      "/healthz": "http://127.0.0.1:8000",
      "/api": "http://127.0.0.1:8000",
    },
  },
  test: {
    environment: "jsdom",
  },
})
