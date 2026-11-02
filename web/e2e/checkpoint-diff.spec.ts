import AxeBuilder from '@axe-core/playwright'
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'

async function openComparison(page: Page, oldText: string | null, newText: string) {
  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()
  const headers = { 'X-Markov-Client': 'web' }
  const projects = await (await page.request.get('/v1/projects')).json()
  // Keep generated comparisons out of the shared demo project's dashboard.
  const projectResponse = await page.request.post('/v1/projects', {
    headers,
    data: { tenant_id: projects[0].tenant_id, name: `Diff fixture ${Date.now()}` },
  })
  expect(projectResponse.ok()).toBeTruthy()
  const project = await projectResponse.json()
  const workspaceResponse = await page.request.post(`/v1/projects/${project.id}/workspaces`, {
    headers,
    data: {
      title: 'Diff verification',
      goal: 'Compare selected file versions without executing their content.',
    },
  })
  expect(workspaceResponse.ok()).toBeTruthy()
  const workspace = await workspaceResponse.json()
  let current
  for (const [index, content] of [oldText, newText].entries()) {
    const draftResponse = await page.request.post(
      `/v1/workspaces/${workspace.id}/checkpoint-drafts`,
      {
        headers,
        data: {
          title: `Diff version ${index + 1}`,
          summary: 'Selected source text.',
          files: content === null ? [] : [{ path: 'sample.py', content, kind: 'code' }],
        },
      },
    )
    expect(draftResponse.ok()).toBeTruthy()
    const draft = (await draftResponse.json()).draft
    const published = await page.request.post(`/v1/checkpoint-drafts/${draft.id}/publish`, {
      headers,
      data: { manifest_sha256: draft.manifest_sha256 },
    })
    expect(published.ok()).toBeTruthy()
    current = await published.json()
  }
  await page.goto(
    `/explorations/${workspace.id}?tab=checkpoints&artifact=${current.artifacts[0].id}`,
  )
  await page.getByRole('dialog').getByRole('button', { name: 'Compare to c1', exact: true }).click()
  return page.getByRole('dialog')
}

test('checkpoint comparison aligns rows, folds context, and remains accessible on mobile', async ({
  page,
}) => {
  const context = Array.from({ length: 20 }, (_, index) => `context_${index + 1}`).join('\n')
  const dialog = await openComparison(
    page,
    `alpha\n${context}\nbeta\ntail\n`,
    `alpha\ninserted\n${context}\nbeta\ntail`,
  )
  await expect(dialog.getByText('No final newline in c2 · selected.')).toBeVisible()
  const region = dialog.getByRole('region', { name: 'Code diff viewer' })
  await expect(region.getByText('context_10', { exact: true })).not.toBeVisible()
  const expand = region.getByRole('button', { name: /Show \d+ unchanged lines/ })
  await expand.focus()
  await page.keyboard.press('Enter')
  await expect(region.getByText('context_10', { exact: true })).toBeVisible()
  await region.getByRole('button', { name: 'Hide unchanged context' }).click()
  await dialog.getByRole('button', { name: 'Split', exact: true }).click()
  await expect(dialog.getByRole('button', { name: 'Split', exact: true })).toHaveAttribute(
    'aria-pressed',
    'true',
  )
  const insertion = region
    .locator('.diff-split-row')
    .filter({ has: page.getByText('inserted', { exact: true }) })
  await expect(insertion.locator('[data-side="old"]')).toHaveClass(/diff-gap/)
  const aligned = region
    .locator('.diff-split-row')
    .filter({ has: page.getByText('beta', { exact: true }) })
  await expect(aligned.locator('[data-side="old"] .diff-line-num')).toHaveText('Earlier line 22')
  await expect(aligned.locator('[data-side="selected"] .diff-line-num')).toHaveText(
    'Selected line 23',
  )
  const accessibility = await new AxeBuilder({ page })
    .include('dialog')
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
    .analyze()
  expect(
    accessibility.violations
      .filter((violation) => ['serious', 'critical'].includes(violation.impact ?? ''))
      .map((violation) => ({
        id: violation.id,
        targets: violation.nodes.map((node) => node.target),
      })),
  ).toEqual([])
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(dialog.getByRole('button', { name: 'Unified', exact: true })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await expect(dialog.getByRole('link', { name: 'Download c1', exact: true })).toBeVisible()
})

test('large checkpoint diffs fall back safely and retain both source downloads', async ({
  page,
}) => {
  const dialog = await openComparison(page, 'old\n'.repeat(20001), 'new\n'.repeat(20001))
  await expect(dialog.getByText(/exceeds the inline diff budget/)).toBeVisible()
  await expect(dialog.getByRole('link', { name: 'Download c1', exact: true })).toBeVisible()
  await expect(dialog.getByRole('link', { name: 'Download c2', exact: true })).toBeVisible()
})

test('empty added files and source markup are represented truthfully', async ({ page }) => {
  let dialog = await openComparison(page, null, '')
  await expect(dialog.getByText('Empty file added.', { exact: true })).toBeVisible()
  await dialog.getByRole('button', { name: 'Close dialog' }).click()
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page.getByRole('button', { name: 'Explore the demo workspace' })).toBeVisible()
  dialog = await openComparison(
    page,
    'plain\n',
    '<script>window.diffShouldNotExecute = true</script>\n',
  )
  await expect(
    dialog.getByText('<script>window.diffShouldNotExecute = true</script>', { exact: true }),
  ).toBeVisible()
  expect(await page.evaluate(() => Reflect.get(window, 'diffShouldNotExecute'))).toBeUndefined()
})
