import AxeBuilder from '@axe-core/playwright'
import { expect, test } from '@playwright/test'

const headers = { 'X-Markov-Client': 'web' }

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
  const setup = page.getByRole('region', { name: 'Setup progress' })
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
  await expect(step('Run the research example from your machine')).toContainText(
    `markov studio example --project ${project.id} --execute-local --yes`,
  )

  // `markov login` stores exactly this kind of revocable API credential.
  const token = await page.request.post('/v1/auth/tokens', {
    headers,
    data: { name: 'CLI on browser-test', days: 1 },
  })
  expect(token.ok(), await token.text()).toBeTruthy()
  await page.reload()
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
