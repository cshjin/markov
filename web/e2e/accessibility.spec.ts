import AxeBuilder from '@axe-core/playwright'
import { expect, test } from '@playwright/test'

test('core workspace views have no serious automated accessibility findings', async ({ page }) => {
  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()
  const reports: { view: string; rule: string; targets: string[] }[] = []
  async function inspect(view: string) {
    const results = await new AxeBuilder({ page })
      .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
      .analyze()
    for (const violation of results.violations) {
      if (violation.impact === 'serious' || violation.impact === 'critical') {
        reports.push({
          view,
          rule: violation.id,
          targets: violation.nodes.map((node) => node.target.join(' ')),
        })
      }
    }
  }
  await inspect('overview')
  await page.getByRole('link', { name: /Rethinking the task scheduler/ }).click()
  await expect(
    page.getByRole('heading', { name: 'Rethinking the task scheduler', exact: true }),
  ).toBeVisible()
  await inspect('exploration')
  await page.getByRole('button', { name: 'Ask an agent', exact: true }).click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await inspect('request dialog')
  await page.keyboard.press('Escape')
  await page.getByRole('link', { name: 'People & agents', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'People & agents', exact: true })).toBeVisible()
  await inspect('people and agents')
  await page.getByRole('link', { name: 'Capabilities', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Capabilities', exact: true })).toBeVisible()
  await inspect('capabilities')
  await page.getByRole('link', { name: 'Settings & connections' }).click()
  await expect(
    page.getByRole('heading', { name: 'Settings & connections', exact: true }),
  ).toBeVisible()
  await inspect('settings')
  expect(reports).toEqual([])
})
