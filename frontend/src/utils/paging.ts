/**
 * 分页全量拉取（Day 1 基础补齐；行为与 D3 工作台原实现一致）
 *
 * 契约 size 上限 100（yaml:51）。页面不假设第一页含全部数据：
 * 逐页请求直到累计条数达到 total。任一页失败由调用方整块置错误并丢弃累计数据。
 */
import { apiRequest } from "../api/client"
import type { PageMeta } from "../types/api"

/** 单页拉取条数（契约 size 上限） */
export const FETCH_ALL_PAGE_SIZE = 100

export type ListPage<T> = PageMeta & { items: T[] }

/**
 * 循环拉取全部分页数据（page 从 1 开始）。
 * - 每页响应后先校验 isActive()：过期返回 null，调用方不得应用任何状态；
 * - 任一分页请求失败 → 抛出，调用方整块置错误；
 * - 累计条数达到 total 结束；某页返回空但累计仍小于 total 视为分页异常；
 * - 不设人为页数上限（total 单调收敛，空页会立即转异常退出）。
 */
export async function fetchAllPages<T>(path: string, isActive: () => boolean): Promise<T[] | null> {
  const items: T[] = []
  let total = 0
  let page = 1
  do {
    const response = await apiRequest<ListPage<T>>({
      path,
      query: { page: String(page), size: String(FETCH_ALL_PAGE_SIZE) },
    })
    if (!isActive()) {
      return null
    }
    const body = response.body
    if (body === null || !Array.isArray(body.items)) {
      throw new Error("响应数据为空，请重试")
    }
    total = body.total
    items.push(...body.items)
    if (body.items.length === 0 && items.length < total) {
      throw new Error("分页数据异常，请重试")
    }
    page += 1
  } while (items.length < total)
  return items
}
