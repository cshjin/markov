import { defineConfig, devices } from '@playwright/test'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const rawPort = (process.env.MARKOV_E2E_PORT ?? '').trim()
const port = rawPort === '' ? 8765 : Number(rawPort)
if (!Number.isInteger(port) || port < 1 || port > 65535) {
  throw new Error(
    `MARKOV_E2E_PORT must be an integer between 1 and 65535 (got ${JSON.stringify(rawPort)})`,
  )
}
const defaultUrl = `http://127.0.0.1:${port}`
export default defineConfig({
  testDir: './e2e',
  fullyParallel: false,
  workers: 1,
  timeout: 60000,
  expect: { timeout: 15000 },
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [['github'], ['html', { open: 'never' }]] : [['list']],
  use: {
    baseURL: process.env.MARKOV_E2E_URL || defaultUrl,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    ...devices['Desktop Chrome'],
    viewport: { width: 1440, height: 1000 },
  },
  webServer: process.env.MARKOV_E2E_URL
    ? undefined
    : {
        command: 'uv run python scripts/e2e_server.py',
        cwd: root,
        url: `${defaultUrl}/healthz`,
        reuseExistingServer: false,
        timeout: 60000,
      },
})
