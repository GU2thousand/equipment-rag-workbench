import assert from 'node:assert/strict'
import { mkdirSync, mkdtempSync } from 'node:fs'
import { join, resolve } from 'node:path'

const url = new URL(process.env.CIVIC_WEB_URL || 'http://127.0.0.1:28421')
assert(url.protocol === 'http:' && ['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)
  && url.href === url.origin + '/', 'CIVIC_WEB_URL must be a local HTTP origin')
export const baseURL = url.origin
export const chrome = process.env.CHROME_PATH
  ? { executablePath: process.env.CHROME_PATH }
  : { channel: 'chrome' }

export function newRun(prefix) {
  const root = resolve(process.env.CIVIC_EVIDENCE_DIR || 'output/playwright')
  mkdirSync(root, { recursive: true })
  return mkdtempSync(join(root, prefix + '-'))
}

export const routes = { ssr: '/baseline', isr: '/' }

export async function compareLanding(page) {
  const cache = {}
  let baseline
  for (const [name, path] of Object.entries(routes)) {
    const response = await page.goto(baseURL + path)
    assert.equal(response.status(), 200)
    assert.equal(response.url(), baseURL + path)
    const title = '想了解哪项政策？'
    assert((await response.text()).includes(title), 'Missing server-rendered title')
    await page.getByRole('heading', { name: title, exact: true }).waitFor()
    const text = await page.locator('body').innerText()
    if (name === 'ssr') baseline = text
    else assert.equal(text, baseline)
    const headers = response.headers()
    cache[name] = { policy: headers['cache-control'], next: headers['x-nextjs-cache'] }
    assert(!await page.evaluate(() => performance.getEntriesByType('resource')
      .some(entry => new URL(entry.name).pathname.startsWith('/v1/'))), 'Landing made an API request')
  }
  assert.match(cache.ssr.policy, /no-store/)
  assert.match(cache.isr.policy, /s-maxage=[1-9]\d*/)
  assert.match(cache.isr.next, /^(HIT|STALE)$/)
  return cache
}
