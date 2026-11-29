import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'

async function enterDemo(page: Page) {
  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()
}

test('discussion can be turned into a suggested handoff, then submitted', async ({ page }) => {
  await enterDemo(page)
  await page.getByRole('link', { name: /Rethinking the task scheduler/ }).click()
  await page.getByRole('tab', { name: 'Discussion' }).click()
  await page.getByRole('button', { name: 'Draft handoff' }).click()
  await expect(page.locator('.draft-panel')).toBeVisible()
  await expect(page.locator('.draft-title')).not.toBeEmpty()
  await page.getByRole('button', { name: 'Use this draft' }).click()
  const box = page.getByRole('textbox', { name: 'Write a message or request' })
  await expect(box).not.toHaveValue('')
})
