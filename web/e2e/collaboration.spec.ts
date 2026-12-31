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

test('two people can access shared work from their own accounts', async ({ page, browser }) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  await enterDemo(page)
  await page.getByRole('link', { name: /Rethinking the task scheduler/ }).click()
  await expect(
    page.getByRole('heading', { name: 'Rethinking the task scheduler', exact: true }),
  ).toBeVisible()
  await page.getByRole('tab', { name: 'Discussion' }).click()
  await page
    .getByRole('textbox', { name: 'Write a message or request' })
    .fill('@jane Could you check the current recovery proposal?')
  await page.getByRole('button', { name: 'Send message', exact: true }).click()
  await expect(
    page.getByText('@jane Could you check the current recovery proposal?', { exact: true }),
  ).toBeVisible()
  const context = await browser.newContext()
  const colleague = await context.newPage()
  await enterDemo(colleague, 'jane')
  await colleague.getByRole('link', { name: /^Inbox/ }).click()
  await colleague.getByRole('button', { name: /^All updates/ }).click()
  await expect(
    colleague.getByRole('button', { name: /New message in Rethinking/ }).first(),
  ).toBeVisible()
  await context.close()
  expect(errors).toEqual([])
})

test('a real UI handoff returns a clearly labeled mock result and can publish a new checkpoint', async ({
  page,
}) => {
  await enterDemo(page)
  await page.getByRole('link', { name: /Rethinking the task scheduler/ }).click()
  await page.getByRole('button', { name: 'Ask an agent', exact: true }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Request title').fill('Browser end-to-end recovery assessment')
  await dialog
    .getByLabel('Goal & expected outcome')
    .fill('Review the current proposal and list the untested assumptions.')
  await dialog.getByRole('button', { name: 'Hand off work' }).click()
  await expect(
    page.getByRole('dialog').getByText('Analysis only · no experiment run'),
  ).toBeVisible()
  await expect(
    page.getByRole('dialog').getByText('Deterministic test response', { exact: true }),
  ).toBeVisible()
  await page.getByRole('dialog').getByRole('button', { name: 'Accept result', exact: true }).click()
  await expect(page.getByRole('dialog').getByText('Accepted', { exact: true })).toBeVisible()
  await page.getByRole('dialog').getByRole('button', { name: 'Use in a new checkpoint' }).click()
  await page.getByRole('dialog').getByLabel('Checkpoint title').fill('Browser-published follow-up')
  await page.getByRole('dialog').getByRole('button', { name: 'Review checkpoint' }).click()
  await expect(page.getByRole('dialog').getByText('IMMUTABLE MANIFEST · SHA-256')).toBeVisible()
  await page
    .getByRole('dialog')
    .getByRole('button', { name: 'Publish checkpoint', exact: true })
    .click()
  await expect(
    page.getByRole('heading', { name: 'Browser-published follow-up', exact: true }),
  ).toBeVisible()
})

test('the owner approves a specific action from the inbox', async ({ page }) => {
  await enterDemo(page)
  await page.getByRole('link', { name: /^Inbox/ }).click()
  await page.getByRole('button', { name: /Approval needed: Compare lease-expiry policies/ }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByText('EXACT ACTION MANIFEST')).toBeVisible()
  await dialog
    .getByLabel('Approval note (optional)')
    .fill('Approved for shared-only comparison of the frozen checkpoint.')
  await dialog.getByRole('button', { name: 'Approve this action' }).click()
  await expect(dialog.getByRole('button', { name: 'Approve this action' })).not.toBeVisible()
  await expect(dialog.getByText('Analysis only · no experiment run')).toBeVisible()
})

test('new user onboarding creates a project and an explicitly previewed checkpoint', async ({
  page,
}) => {
  await page.goto('/')
  await page.getByRole('button', { name: 'Create an account', exact: true }).click()
  const suffix = Date.now().toString(36)
  await page.getByLabel('Your name', { exact: true }).fill('New Collaborator')
  await page.getByLabel('Your @handle').fill(`new-${suffix}`)
  await page.getByLabel('Email address').fill(`new-${suffix}@example.org`)
  await page.getByLabel('Password', { exact: true }).fill('browser-test-password-2026')
  await page.getByRole('button', { name: 'Create your account', exact: true }).click()
  await page
    .getByRole('main')
    .getByRole('button', { name: 'Create your first project', exact: true })
    .click()
  await page.getByRole('dialog').getByLabel('Project name').fill('Onboarding project')
  await page
    .getByRole('dialog')
    .getByRole('button', { name: 'Create project', exact: true })
    .click()
  await page.getByRole('button', { name: 'Start your first exploration', exact: true }).click()
  await page.getByRole('dialog').getByLabel('Exploration title').fill('An unpushed idea')
  await page
    .getByRole('dialog')
    .getByLabel('What does progress look like?')
    .fill('Share a design without pushing any source changes.')
  await page
    .getByRole('dialog')
    .getByRole('button', { name: 'Start exploration', exact: true })
    .click()
  await page.getByRole('button', { name: 'Publish checkpoint', exact: true }).click()
  await page.getByRole('dialog').getByLabel('Checkpoint title').fill('First shared observation')
  await page
    .getByRole('dialog')
    .getByLabel('Where does the work stand?')
    .fill('This is a proposal, not an execution record.')
  await page.getByRole('dialog').getByRole('button', { name: 'Review checkpoint' }).click()
  await expect(page.getByRole('dialog').getByText('Project members · 1 people')).toBeVisible()
  await page
    .getByRole('dialog')
    .getByRole('button', { name: 'Publish checkpoint', exact: true })
    .click()
  await expect(page.getByRole('heading', { name: 'First shared observation' })).toBeVisible()
})

test('global search and all core views load without browser exceptions', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  await enterDemo(page)
  await page.keyboard.press('Control+k')
  await page.getByRole('textbox', { name: 'Search shared work' }).fill('scheduler')
  await expect(
    page
      .getByRole('dialog')
      .getByRole('button', { name: /scheduler-proposal.md/ })
      .first(),
  ).toBeVisible()
  await page
    .getByRole('dialog')
    .getByRole('button', { name: /scheduler-proposal.md/ })
    .first()
    .click()
  await expect(
    page.getByRole('dialog').getByRole('heading', { name: 'design/scheduler-proposal.md' }),
  ).toBeVisible()
  await page.getByRole('dialog').getByRole('button', { name: 'Close dialog' }).click()
  for (const name of [
    'Overview',
    'Discussion',
    'Checkpoints',
    'Work queue',
    'Evidence',
    'Decisions',
    'History',
  ]) {
    await page.getByRole('tab', { name, exact: false }).click()
    await expect(page.getByRole('tabpanel')).toBeVisible()
  }
  await page.getByRole('link', { name: 'People & agents', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'People & agents', exact: true })).toBeVisible()
  await page.getByRole('link', { name: 'Settings & connections' }).click()
  await expect(
    page.getByRole('heading', { name: 'Settings & connections', exact: true }),
  ).toBeVisible()
  expect(errors).toEqual([])
})

test('mobile navigation and an exploration fit the viewport', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await enterDemo(page)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
    true,
  )
  await page.getByRole('button', { name: 'Open navigation' }).click()
  await page.getByRole('link', { name: 'Explorations', exact: true }).click()
  await page.getByRole('link', { name: /Rethinking the task scheduler/ }).click()
  await expect(
    page.getByRole('heading', { name: 'Rethinking the task scheduler', exact: true }),
  ).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
    true,
  )
  await page.getByRole('tab', { name: 'Discussion' }).click()
  await expect(page.getByRole('textbox', { name: 'Write a message or request' })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
    true,
  )
})
