import { basename } from 'node:path'
import { defineConfig, devices } from '@playwright/test'
import { baseURL, chrome, newRun } from './browser.mjs'

process.env.PLAYWRIGHT_NO_COPY_PROMPT = '1'
if (!process.env.TEST_WORKER_INDEX && !process.argv.includes('--list')) {
  process.env.CIVIC_BROWSER_RUN = newRun('browser')
  console.log('Browser evidence', basename(process.env.CIVIC_BROWSER_RUN))
}

export default defineConfig({
  testMatch: '*.spec.mjs',
  workers: 1,
  retries: 0,
  timeout: 90_000,
  expect: { timeout: 15_000 },
  forbidOnly: true,
  preserveOutput: 'never',
  reporter: 'list',
  use: {
    baseURL,
    browserName: 'chromium',
    launchOptions: chrome,
    locale: 'zh-CN',
    serviceWorkers: 'block',
    screenshot: 'off',
    trace: 'off',
    video: 'off',
  },
  projects: [
    { name: 'desktop', use: { viewport: { width: 1440, height: 900 } } },
    { name: 'mobile', use: { ...devices['Pixel 5'], viewport: { width: 360, height: 800 } } },
  ],
})
