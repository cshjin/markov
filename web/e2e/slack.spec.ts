import { expect, test } from '@playwright/test'
import AxeBuilder from '@axe-core/playwright'

const headers = { 'X-Markov-Client': 'web' }

test('Slack app UI: readiness, link code, manifest copy & mode switch, error retry, bind/unbind, and WCAG 2.1 AA', async ({
  page,
}) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))

  // Spy on clipboard writes so we can assert copied manifest YAML deterministically.
  await page.addInitScript(() => {
    const writes: string[] = []
    ;(window as unknown as { __copiedTexts: string[] }).__copiedTexts = writes
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: {
        writeText: async (text: string) => {
          writes.push(text)
        },
      },
    })
  })

  // Sign in as John (demo owner).
  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()

  // Verify /v1/slack/status reports transport-specific readiness and never exposes tokens.
  const statusRes = await page.request.get('/v1/slack/status')
  expect(statusRes.ok()).toBeTruthy()
  const statusText = await statusRes.text()
  expect(statusText).not.toContain('xoxb-')
  expect(statusText).not.toContain('xapp-')
  expect(statusText).not.toContain('signing_secret')
  const statusJson = JSON.parse(statusText) as {
    socket_ready: boolean
    http_ready: boolean
    missing: string[]
  }
  expect(statusJson.socket_ready).toBe(false)
  expect(statusJson.http_ready).toBe(false)
  expect(statusJson.missing).toEqual(
    expect.arrayContaining(['MARKOV_SLACK_SIGNING_SECRET', 'MARKOV_SLACK_BOT_TOKEN']),
  )

  // Open People & agents -> Slack app panel: check readiness, generate code, copy both manifests.
  await page.goto('/team')
  await expect(page.getByRole('heading', { name: 'People & agents' })).toBeVisible()
  const slackPanel = page.getByRole('region', { name: 'Slack app' })
  await expect(slackPanel).toBeVisible()
  await expect(slackPanel.getByText('HTTP webhooks incomplete')).toBeVisible()
  await expect(slackPanel.getByText(/MARKOV_SLACK_BOT_TOKEN/)).toBeVisible()

  await slackPanel.getByRole('button', { name: 'Generate link code' }).click()
  const codeBox = slackPanel.getByRole('region', { name: 'Generated Slack link code' })
  await expect(codeBox).toBeVisible()
  await expect(codeBox.locator('code')).toContainText('/markov link MK-')

  await slackPanel.getByRole('button', { name: 'Slack app manifest' }).click()
  const manifestBox = slackPanel.getByRole('region', { name: 'Slack app manifest' })
  await expect(manifestBox).toBeVisible()
  await expect(manifestBox.locator('pre')).toContainText('socket_mode_enabled: true')

  // L4: Click copy on Socket Mode manifest and verify exact copied YAML content!
  await manifestBox.getByRole('button', { name: 'Copy Socket Mode manifest' }).click()
  const copiedSocket = await page.evaluate(() => {
    const list = (window as unknown as { __copiedTexts: string[] }).__copiedTexts
    return list[list.length - 1] ?? ''
  })
  expect(copiedSocket).toContain('socket_mode_enabled: true')
  expect(copiedSocket).toContain('name: "Markov"')
  expect(copiedSocket).not.toContain('xoxb-')
  expect(copiedSocket).not.toContain('xapp-')

  // L4: Switch to Signed HTTP webhooks mode, verify webhook URLs, and copy HTTP manifest!
  await manifestBox.getByRole('button', { name: 'Signed HTTP webhooks' }).click()
  await expect(manifestBox.locator('pre')).toContainText('socket_mode_enabled: false')
  await expect(manifestBox.locator('pre')).toContainText('/v1/slack/commands')
  await expect(manifestBox.locator('pre')).toContainText('/v1/slack/events')
  await expect(manifestBox.locator('pre')).toContainText('/v1/slack/interactions')
  await manifestBox.getByRole('button', { name: 'Copy HTTP manifest' }).click()
  const copiedHttp = await page.evaluate(() => {
    const list = (window as unknown as { __copiedTexts: string[] }).__copiedTexts
    return list[list.length - 1] ?? ''
  })
  expect(copiedHttp).toContain('socket_mode_enabled: false')
  expect(copiedHttp).toContain('/v1/slack/commands')
  expect(copiedHttp).toContain('/v1/slack/interactions')

  // WCAG 2.1 AA check on Team page with Slack panel & manifest expanded.
  const teamAxe = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
    .analyze()
  expect(
    teamAxe.violations
      .filter((v) => ['critical', 'serious'].includes(v.impact ?? ''))
      .map((v) => ({ rule: v.id, targets: v.nodes.map((n) => n.target) })),
  ).toEqual([])

  // Create a clean exploration and verify L1 error/retry state + bind/unbind in SlackBindingsDialog.
  const projects = await (await page.request.get('/v1/projects')).json()
  const workspace = await (
    await page.request.post(`/v1/projects/${projects[0].id}/workspaces`, {
      headers,
      data: {
        title: 'Slack channel binding study',
        goal: 'Verify Slack channel binding, error state, and unbinding from the exploration header.',
      },
    })
  ).json()

  // L1: Simulate a failing slack-bindings fetch and confirm ErrorState appears (never fake empty!).
  let failBindings = true
  await page.route(`**/v1/workspaces/${workspace.id}/slack-bindings`, async (route) => {
    if (route.request().method() === 'GET' && failBindings) {
      await route.fulfill({
        status: 500,
        contentType: 'application/json',
        body: JSON.stringify({
          error: { code: 'SERVER_ERROR', message: 'Temporary bindings read failure.' },
        }),
      })
      return
    }
    await route.continue()
  })

  await page.goto(`/explorations/${workspace.id}`)
  await expect(page.getByRole('heading', { name: workspace.title, exact: true })).toBeVisible()

  await page.getByRole('button', { name: 'Slack channel bindings' }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('heading', { name: 'Slack channel bindings' })).toBeVisible()
  await expect(dialog.getByText('Temporary bindings read failure.')).toBeVisible()
  await expect(dialog.getByText('No Slack channel bound yet.')).toHaveCount(0)

  // Retry succeeds and shows the true empty state.
  failBindings = false
  await dialog.getByRole('button', { name: /Try again/i }).click()
  await expect(dialog.getByText('No Slack channel bound yet.')).toBeVisible()

  await dialog.getByLabel('Slack team ID').fill('T01234ABCDE')
  await dialog.getByLabel('Slack channel ID').fill('C01234SLACK')
  await dialog.getByLabel('Channel label (optional)').fill('#lease-study')

  const dialogAxeBefore = await new AxeBuilder({ page })
    .include('dialog[open]')
    .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
    .analyze()
  expect(
    dialogAxeBefore.violations
      .filter((v) => ['critical', 'serious'].includes(v.impact ?? ''))
      .map((v) => ({ rule: v.id, targets: v.nodes.map((n) => n.target) })),
  ).toEqual([])

  await dialog.getByRole('button', { name: 'Bind Slack channel' }).click()
  const boundList = dialog.getByRole('list', { name: 'Bound Slack channels' })
  await expect(boundList).toContainText('#lease-study')
  await expect(boundList).toContainText('T01234ABCDE')
  await expect(boundList).toContainText('C01234SLACK')

  const dialogAxeAfter = await new AxeBuilder({ page })
    .include('dialog[open]')
    .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
    .analyze()
  expect(
    dialogAxeAfter.violations
      .filter((v) => ['critical', 'serious'].includes(v.impact ?? ''))
      .map((v) => ({ rule: v.id, targets: v.nodes.map((n) => n.target) })),
  ).toEqual([])

  await boundList.getByRole('button', { name: 'Unbind' }).click()
  await expect(dialog.getByText('No Slack channel bound yet.')).toBeVisible()
  await dialog.getByRole('button', { name: 'Done' }).click()

  expect(errors).toEqual([])
})
