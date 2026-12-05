/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_API_BASE?: string
  readonly VITE_USE_MOCK?: string
  /** 逐接口真实路由清单："METHOD /path" 逗号分隔；空/未设置＝不改变全局 Mock 语义 */
  readonly VITE_REAL_API?: string
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}
