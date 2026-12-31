import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'

async function enterDemo(page: Page, persona = 'john') {
  await page.goto('/')
  await page
    .getByRole('button', {
      name: persona === 'john' ? 'Explore the demo workspace' : /Or join as Jane Doe/,
    })
    .click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()
}

test('the capability directory lists built-ins and versions owner-registered applications', async ({
  page,
  browser,
}) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  // A retried run publishes its own descriptor instead of conflicting with the first attempt's.
  const suffix = Date.now().toString(36)
  const title = `Team notebook ${suffix}`
  await enterDemo(page)
  await page.getByRole('link', { name: 'Capabilities', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Capabilities', exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Agent analysis', exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Compute', exact: true }).click()
  await expect(
    page.getByRole('heading', { name: 'Slurm facility jobs', exact: true }),
  ).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Agent analysis', exact: true })).toHaveCount(0)
  await page.getByRole('button', { name: 'All capabilities', exact: true }).click()

  await page.getByRole('button', { name: 'Register an application', exact: true }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Name', { exact: true }).fill(title)
  await dialog.getByLabel('Capability key', { exact: true }).fill(`notebook-${suffix}`)
  await dialog.getByLabel('Category', { exact: true }).selectOption('notebook')
  await dialog.getByLabel('Provider', { exact: true }).fill('Reviewed notebook service')
  await dialog
    .getByLabel('Application address', { exact: true })
    .fill('https://notebook.example.org/lab')
  await dialog
    .getByLabel('Description and access requirements', { exact: true })
    .fill('Shared notebooks, under their own sign-in.')
  await dialog.getByRole('button', { name: 'Register', exact: true }).click()
  const card = page.locator('.capability-card', { hasText: title })
  await expect(card.getByRole('link', { name: 'Open application' })).toHaveAttribute(
    'href',
    'https://notebook.example.org/lab',
  )
  await expect(card).toContainText('v1')

  await card.getByRole('button', { name: `Edit ${title}` }).click()
  await page.getByRole('dialog').getByLabel('Offer this capability to the project').uncheck()
  await page.getByRole('dialog').getByRole('button', { name: 'Publish new version' }).click()
  await expect(card).toContainText('v2')
  await expect(card).toContainText('Disabled')
  await expect(card.getByRole('link', { name: 'Open application' })).toHaveCount(0)

  const context = await browser.newContext()
  const colleague = await context.newPage()
  await enterDemo(colleague, 'jane')
  await colleague.getByRole('link', { name: 'Capabilities', exact: true }).click()
  await expect(colleague.locator('.capability-card', { hasText: title })).toContainText('Disabled')
  await expect(colleague.getByRole('button', { name: 'Register an application' })).toHaveCount(0)
  await expect(colleague.getByRole('button', { name: `Edit ${title}` })).toHaveCount(0)
  await context.close()
  expect(errors).toEqual([])
})
