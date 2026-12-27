import { defineConfig, devices } from '@playwright/test'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const port = process.env.MARKOV_E2E_PORT || '8765'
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
