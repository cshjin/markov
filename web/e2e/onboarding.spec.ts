import AxeBuilder from '@axe-core/playwright'
import { expect, test } from '@playwright/test'

test('get started names this server and checks itself off from recorded state', async ({
  page,
}) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()
  // The demo's seeded work satisfies none of the steps.
  const setup = page.getByRole('region', { name: 'Setup progress' })
  await expect(setup).toContainText('Setup · 0 of 4 done')
  await expect(setup).toContainText('Next: Connect your terminal')
  await setup.getByRole('button', { name: 'Continue setup' }).click()
  await expect(page.getByRole('heading', { name: 'Get started', exact: true })).toBeVisible()

  const origin = new URL(page.url()).origin
  const project = (await (await page.request.get('/v1/projects')).json())[0]
  const step = (title: string) =>
    page.getByRole('listitem').filter({ has: page.getByRole('heading', { name: title }) })
  const terminal = step('Connect your terminal')
  await expect(terminal).toContainText('To do')
  await expect(terminal).toContainText(`markov login --url ${origin}`)
  await expect(step('Run a study from your machine')).toContainText(
    `markov studio example --project ${project.id} --execute-local --yes`,
  )

  // A token created in the browser is not a terminal that signed in.
  const token = await page.request.post('/v1/auth/tokens', {
    headers: { 'X-Markov-Client': 'web' },
    data: { name: 'Browser-created token', days: 1 },
  })
  expect(token.ok(), await token.text()).toBeTruthy()
  await page.reload()
  await expect(terminal).toContainText('To do')

  // What `markov login` does: a device code approved on the Connect a device page.
  const started = await (
    await page.request.post('/v1/auth/device/start', {
      headers: { 'X-Markov-Client': 'web' },
      data: { name: 'CLI on browser-test' },
    })
  ).json()
  await page.goto('/connect')
  await page.getByLabel('Device authorization code').fill(started.user_code)
  await page.getByRole('button', { name: 'Find device' }).click()
  await page.getByRole('button', { name: 'Authorize this device' }).click()
  await expect(page.getByText('Connected. You can close this page.')).toBeVisible()
  const issued = await (
    await page.request.post('/v1/auth/device/token', {
      headers: { 'X-Markov-Client': 'web' },
      data: { device_code: started.device_code },
    })
  ).json()
  expect(issued.status).toBe('approved')
  await page.goto('/start')
  await expect(terminal).toContainText('Done')
  await expect(terminal).toContainText('CLI on browser-test')

  const accessibility = await new AxeBuilder({ page })
    .include('.start-page')
    .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
    .analyze()
  expect(
    accessibility.violations
      .filter((v) => ['serious', 'critical'].includes(v.impact ?? ''))
      .map((v) => ({ rule: v.id, nodes: v.nodes.map((n) => n.target) })),
  ).toEqual([])
  expect(errors).toEqual([])
})

test('the old research studio address opens explorations', async ({ page }) => {
  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()
  await page.goto('/studio')
  await expect(page).toHaveURL(/\/explorations$/)
  await expect(page.getByRole('heading', { name: 'Explorations', exact: true })).toBeVisible()
})

test('exploration and research tabs follow the arrow keys', async ({ page }) => {
  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await page.getByRole('link', { name: /Rethinking the task scheduler/ }).click()
  const overview = page.getByRole('tab', { name: 'Overview', exact: true })
  await overview.focus()
  await page.keyboard.press('ArrowRight')
  await expect(page.getByRole('tab', { name: 'Brief', exact: true })).toBeFocused()
  await page.keyboard.press('ArrowRight')
  const research = page.getByRole('tab', { name: 'Research', exact: true })
  await expect(research).toBeFocused()
  await expect(research).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByRole('tabpanel').first()).toHaveAttribute(
    'aria-labelledby',
    'exploration-tab-research',
  )
  const inputs = page.getByRole('tab', { name: /Inputs & decisions/ })
  await expect(inputs).toHaveAttribute('aria-selected', 'true')
  await inputs.focus()
  await page.keyboard.press('Home')
  await expect(page.getByRole('tab', { name: /Figures & discussion/ })).toBeFocused()
  await expect(page).toHaveURL(/studio=figures/)
})
