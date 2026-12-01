import { afterEach, expect, test, vi } from 'vitest'
import { fetchHealth } from './health'

afterEach(() => vi.unstubAllGlobals())

test('returns connected only for the expected health response', async () => {
  const fetch = vi.fn().mockResolvedValue(Response.json({
    status: 'ok',
    service: 'rag-backend',
    verification: 'process_only',
  }))
  vi.stubGlobal('fetch', fetch)

  await expect(fetchHealth()).resolves.toBe('connected')
  expect(fetch).toHaveBeenCalledWith('/api/health')
})

test('rejects a 200 response with an invalid body', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json({})))
  await expect(fetchHealth()).rejects.toThrow('健康检查响应不符合约定')
})

test('rejects a network error', async () => {
  const error = new TypeError('Network unavailable')
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(error))
  await expect(fetchHealth()).rejects.toBe(error)
})
