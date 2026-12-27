import { expect, test } from '@playwright/test'
import AxeBuilder from '@axe-core/playwright'

const headers = { 'X-Markov-Client': 'web' }

test('Slack app UI: generate link code, copy Socket Mode manifest, bind/unbind channel, and WCAG 2.1 AA', async ({
  page,
}) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))

  // Sign in as Jin (demo owner).
  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()

  // Verify /v1/slack/status never exposes tokens.
  const statusRes = await page.request.get('/v1/slack/status')
  expect(statusRes.ok()).toBeTruthy()
  const statusText = await statusRes.text()
  expect(statusText).not.toContain('xoxb-')
  expect(statusText).not.toContain('xapp-')
  expect(statusText).not.toContain('signing_secret')

  // Open People & agents -> Slack app panel: generate a one-use link code and inspect Socket Mode manifest.
  await page.goto('/team')
  await expect(page.getByRole('heading', { name: 'People & agents' })).toBeVisible()
  const slackPanel = page.getByRole('region', { name: 'Slack app' })
  await expect(slackPanel).toBeVisible()

  await slackPanel.getByRole('button', { name: 'Generate link code' }).click()
  const codeBox = slackPanel.getByRole('region', { name: 'Generated Slack link code' })
  await expect(codeBox).toBeVisible()
  await expect(codeBox.locator('code')).toContainText('/markov link MK-')

  await slackPanel.getByRole('button', { name: 'Slack app manifest' }).click()
  const manifestBox = slackPanel.getByRole('region', { name: 'Slack app manifest' })
  await expect(manifestBox).toBeVisible()
  await expect(manifestBox.locator('pre')).toContainText('socket_mode_enabled: true')
  await expect(manifestBox.getByRole('button', { name: 'Copy Socket Mode manifest' })).toBeVisible()

  // WCAG 2.1 AA check on Team page with Slack panel expanded.
  const teamAxe = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
    .analyze()
  expect(
    teamAxe.violations
      .filter((v) => ['critical', 'serious'].includes(v.impact ?? ''))
      .map((v) => ({ rule: v.id, targets: v.nodes.map((n) => n.target) })),
  ).toEqual([])

  // Create a clean exploration and bind/unbind a Slack channel in the Workspace UI.
  const projects = await (await page.request.get('/v1/projects')).json()
  const workspace = await (
    await page.request.post(`/v1/projects/${projects[0].id}/workspaces`, {
      headers,
      data: {
        title: 'Slack channel binding study',
        goal: 'Verify Slack channel binding and unbinding from the exploration header.',
      },
    })
  ).json()

  await page.goto(`/explorations/${workspace.id}`)
  await expect(page.getByRole('heading', { name: workspace.title, exact: true })).toBeVisible()

  await page.getByRole('button', { name: 'Slack channel bindings' }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('heading', { name: 'Slack channel bindings' })).toBeVisible()

  await dialog.getByLabel('Slack team ID').fill('T01234ABCDE')
  await dialog.getByLabel('Slack channel ID').fill('C01234SLACK')
  await dialog.getByLabel('Channel label (optional)').fill('#lease-study')

  // WCAG 2.1 AA check on SlackBindingsDialog before binding.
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

  // WCAG 2.1 AA check on SlackBindingsDialog with bound channel row.
  const dialogAxeAfter = await new AxeBuilder({ page })
    .include('dialog[open]')
    .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
    .analyze()
  expect(
    dialogAxeAfter.violations
      .filter((v) => ['critical', 'serious'].includes(v.impact ?? ''))
      .map((v) => ({ rule: v.id, targets: v.nodes.map((n) => n.target) })),
  ).toEqual([])

  // Unbind the channel cleanly.
  await boundList.getByRole('button', { name: 'Unbind' }).click()
  await expect(dialog.getByText('No Slack channel bound yet.')).toBeVisible()
  await dialog.getByRole('button', { name: 'Done' }).click()

  expect(errors).toEqual([])
})
