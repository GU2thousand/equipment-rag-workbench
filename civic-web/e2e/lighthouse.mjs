import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { writeFileSync } from 'node:fs'
import { availableParallelism, loadavg } from 'node:os'
import { basename, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { gzipSync } from 'node:zlib'
import { chromium } from '@playwright/test'
import { baseURL, chrome, compareLanding, newRun, routes } from './browser.mjs'

const rounds = 5
const output = newRun('lighthouse')
const cli = fileURLToPath(import.meta.resolve('lighthouse/cli/index.js'))
console.log('Lighthouse evidence', basename(output))

const browser = await chromium.launch(chrome)
const report = {
  rounds, node: process.version, chrome: browser.version(), cores: availableParallelism(),
  initialLoad: loadavg(), samples: [], failures: [],
}
try {
  const page = await browser.newPage({ locale: 'zh-CN' })
  report.cache = await compareLanding(page)
} finally {
  await browser.close()
}

function audit(url, archive) {
  const result = spawnSync(process.execPath, [
    cli, url, '--preset=desktop', '--only-categories=performance', '--throttling-method=provided',
    '--output=json', '--output-path=stdout', '--quiet', '--no-enable-error-reporting',
    '--chrome-flags=--headless --disable-background-networking',
  ], { timeout: 120_000, maxBuffer: 32 * 1024 * 1024 })
  if (result.stdout?.length) writeFileSync(join(output, archive), gzipSync(result.stdout))
  if (result.status !== 0) {
    process.stderr.write(result.stderr || '')
    throw new Error('Lighthouse failed: ' + (result.error?.code || result.signal || result.status))
  }
  const run = JSON.parse(result.stdout)
  assert(!run.runtimeError, run.runtimeError?.code)
  assert.equal(run.finalDisplayedUrl, url)
  assert.equal(run.configSettings.formFactor, 'desktop')
  assert.equal(run.configSettings.throttlingMethod, 'provided')
  const audits = run.audits
  const resources = audits['network-requests'].details.items.filter(r => /^https?:/.test(r.url))
  const doc = resources.find(r => r.url === url && r.resourceType === 'Document')
  assert(doc && doc.transferSize > 0 && doc.cache === 'none', 'Missing cold document request')
  assert(resources.some(r => r.resourceType === 'Script'), 'Missing app scripts')
  assert(resources.every(r => new URL(r.url).origin === baseURL && r.finished
    && r.statusCode === 200 && !new URL(r.url).pathname.startsWith('/v1/')), 'Unexpected request')
  const errors = Object.values(audits).filter(a => a.scoreDisplayMode === 'error')
  assert.equal(errors.length, 0, errors.map(a => a.id).join(', '))
  const metrics = audits.metrics.details.items[0]
  const fcp = audits['first-contentful-paint'].numericValue
  const lcp = audits['largest-contentful-paint'].numericValue
  assert(fcp > 0 && Math.round(fcp) === metrics.observedFirstContentfulPaint)
  assert(lcp > 0 && metrics.timeToFirstByte >= 0)
  return {
    lighthouse: run.lighthouseVersion, started: run.fetchTime,
    warnings: run.runWarnings, requests: resources.length, documentBytes: doc.transferSize,
    fcpMs: fcp, lcpMs: lcp, ttfbMs: metrics.timeToFirstByte,
    mainThreadMs: audits['mainthread-work-breakdown'].numericValue,
    score: run.categories.performance.score,
  }
}

for (let round = 1; round <= rounds; round++) {
  for (const [name, path] of Object.entries(routes)) {
    const archive = round + '-' + name + '.json.gz'
    try {
      const sample = audit(baseURL + path, archive)
      report.samples.push({ round, name, archive, ...sample })
      console.log(round, name, sample.fcpMs, 'ms FCP')
    } catch (error) {
      report.failures.push({ round, name, archive, error: error.message })
      console.error(round, name, error.message)
    }
  }
}

function range(values) {
  values.sort((a, b) => a - b)
  return { min: values[0], median: values[Math.floor(values.length / 2)], max: values.at(-1) }
}

report.finalLoad = loadavg()
if (report.failures.length) {
  report.verdict = 'incomplete'
  process.exitCode = 1
} else {
  report.summary = {}
  for (const name of Object.keys(routes)) {
    const runs = report.samples.filter(row => row.name === name)
    report.summary[name] = {}
    for (const field of ['fcpMs', 'lcpMs', 'ttfbMs', 'score']) {
      report.summary[name][field] = range(runs.map(row => row[field]))
    }
  }
  const ssr = report.summary.ssr.fcpMs
  const isr = report.summary.isr.fcpMs
  report.isrMinusSsrMs = isr.median - ssr.median
  report.rangeMs = Math.max(ssr.max - ssr.min, isr.max - isr.min)
  report.verdict = Math.abs(report.isrMinusSsrMs) <= report.rangeMs
    ? 'no measurable FCP difference' : 'median gap exceeds spread, inspect raw reports for cause'
  console.log(report.summary, report.verdict)
}
writeFileSync(join(output, 'summary.json'), JSON.stringify(report, null, 2) + '\n')
