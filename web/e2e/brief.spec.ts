import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import AxeBuilder from '@axe-core/playwright'

const headers = { 'X-Markov-Client': 'web' }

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

test('the brief shows what is settled and open, what changed, and a cited summary', async ({
  page,
  browser,
}) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  await enterDemo(page)
  await page.getByRole('link', { name: /Rethinking the task scheduler/ }).click()
  // Staying on the brief for a moment records that John has looked.
  const marked = page.waitForResponse(
    (response) => response.url().endsWith('/viewed') && response.ok(),
  )
  await page.getByRole('tab', { name: 'Brief' }).click()
  const workspaceId = new URL(page.url()).pathname.split('/').pop()!
  await expect(page.getByRole('heading', { name: 'Settled', exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Open', exact: true })).toBeVisible()
  // Publication is not acceptance: an unaccepted current checkpoint is still open.
  await expect(
    page.getByText(/^(Current, not accepted|Accepted and current): c\d+ · /),
  ).toBeVisible()
  await expect(page.getByRole('heading', { name: /Decisions in effect/ })).toBeVisible()
  await expect(page.getByRole('heading', { name: /^Waiting on / }).first()).toBeVisible()
  await expect(page.getByRole('button', { name: 'Since you last looked' })).toHaveAttribute(
    'aria-pressed',
    'true',
  )
  const accessibility = await new AxeBuilder({ page })
    .include('.brief')
    .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
    .analyze()
  expect(
    accessibility.violations
      .filter((violation) => ['critical', 'serious'].includes(violation.impact ?? ''))
      .map((violation) => ({ rule: violation.id, targets: violation.nodes.map((n) => n.target) })),
  ).toEqual([])

  await marked
  // A summary is written only on request, labelled, and its citations open records.
  await page.getByRole('button', { name: 'Summarize with the model' }).click()
  await expect(page.getByText('Model summary — not evidence')).toBeVisible()
  const withSummary = await new AxeBuilder({ page })
    .include('.brief')
    .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
    .analyze()
  expect(
    withSummary.violations.filter((violation) =>
      ['critical', 'serious'].includes(violation.impact ?? ''),
    ),
  ).toEqual([])
  const chip = page.locator('.citation-chip').first()
  await expect(chip).toBeVisible()
  await chip.click()
  await expect(page.getByRole('tab', { name: 'Checkpoints' })).toHaveAttribute(
    'aria-selected',
    'true',
  )

  // Opening the brief recorded John's marker, so a colleague's message is news next time.
  const context = await browser.newContext()
  const colleague = await context.newPage()
  await enterDemo(colleague, 'jane')
  const posted = await colleague.request.post(`/v1/workspaces/${workspaceId}/messages`, {
    headers: { ...headers, 'Idempotency-Key': `brief-${Date.now().toString(36)}` },
    data: { body: 'I re-read c2; the lease section still needs an owner.' },
  })
  expect(posted.ok()).toBeTruthy()
  await context.close()
  // Returning to the tab shows current records, not the earlier visit's.
  await page.getByRole('tab', { name: 'Brief' }).click()
  const news = page.getByRole('region', { name: 'Since you last looked' })
  await expect(news).toContainText('What others changed')
  await expect(news).toContainText('1 message created')
  await expect(page.getByText(/You last looked/)).toBeVisible()
  await page.getByRole('button', { name: 'Everything' }).click()
  await expect(page.getByRole('region', { name: 'Recent activity' })).toBeVisible()
  expect(errors).toEqual([])
})
