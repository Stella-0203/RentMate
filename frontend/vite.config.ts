import path from "node:path"
import { fileURLToPath } from "node:url"
import { loadEnv } from "vite"
import type { Plugin } from "vite"
import { defineConfig } from "vitest/config"
import vue from "@vitejs/plugin-vue"

const FRONTEND_ROOT = path.dirname(fileURLToPath(import.meta.url))
const REPOSITORY_ROOT = path.resolve(FRONTEND_ROOT, "..")
const PRODUCTION_MOCK_ADAPTER = path.resolve(FRONTEND_ROOT, "src/api/mock-adapter.prod.ts")

/**
 * Production builds always use the real API. Swap the development Mock adapter
 * for the fail-closed production adapter so no Mock routes/sessions/fixtures
 * enter the release module graph. Development (`vite`) and Vitest are untouched.
 */
function productionMockIsolation(): Plugin {
  return {
    name: "rentmate-production-mock-isolation",
    enforce: "pre",
    apply: "build",
    resolveId(source) {
      if (/(?:^|\/)mock-adapter(?:\.ts)?$/.test(source)) {
        return PRODUCTION_MOCK_ADAPTER
      }
      return null
    },
  }
}

export default defineConfig(({ command, mode }) => {
  if (command === "build") {
    const env = loadEnv(mode, REPOSITORY_ROOT, "VITE_")
    const rawUseMock = env.VITE_USE_MOCK
    const normalizedUseMock = rawUseMock?.trim().toLowerCase() ?? ""
    if (normalizedUseMock === "true") {
      throw new Error(
        "Production builds always use the real API: VITE_USE_MOCK=true is only supported in development and tests.",
      )
    }
    if (normalizedUseMock !== "" && normalizedUseMock !== "false") {
      throw new Error(
        `VITE_USE_MOCK 配置非法：${JSON.stringify(rawUseMock)}。正式构建仅接受未设置或 "false"。`,
      )
    }
  }
  return {
    envDir: "..",
    plugins: [vue(), ...(command === "build" ? [productionMockIsolation()] : [])],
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
  }
})
