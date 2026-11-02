import { readFile } from 'node:fs/promises'
import { expect, test } from '@playwright/test'

test('checkpoint archives download the selected version, including deletion-only snapshots', async ({
  page,
}) => {
  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()
  const headers = { 'X-Markov-Client': 'web' }
  const projects = await (await page.request.get('/v1/projects')).json()
  const projectResponse = await page.request.post('/v1/projects', {
    headers,
    data: { tenant_id: projects[0].tenant_id, name: 'Archive test project' },
  })
  expect(projectResponse.ok()).toBeTruthy()
  const project = await projectResponse.json()
  const workspaceResponse = await page.request.post(`/v1/projects/${project.id}/workspaces`, {
    headers,
    data: { title: 'Archive verification', goal: 'Export the exact selected checkpoint.' },
  })
  expect(workspaceResponse.ok()).toBeTruthy()
  const workspace = await workspaceResponse.json()
  const versions = []
  for (let version = 1; version <= 2; version++) {
    const preview = await page.request.post(`/v1/workspaces/${workspace.id}/checkpoint-drafts`, {
      headers,
      data: {
        title: `Archive c${version}`,
        summary: version === 1 ? 'Selected file.' : 'An explicit deletion-only snapshot.',
        files: version === 1 ? [{ path: 'before.txt', content: 'Original contents.' }] : [],
        deleted_paths: version === 2 ? ['before.txt'] : [],
      },
    })
    expect(preview.ok()).toBeTruthy()
    const draft = (await preview.json()).draft
    const published = await page.request.post(`/v1/checkpoint-drafts/${draft.id}/publish`, {
      headers,
      data: { manifest_sha256: draft.manifest_sha256 },
    })
    expect(published.ok()).toBeTruthy()
    versions.push(await published.json())
  }
  await page.goto(`/explorations/${workspace.id}?tab=checkpoints&checkpoint=${versions[0].id}`)
  const link = page.getByRole('link', { name: 'Download archive (.zip)', exact: true })
  await expect(link).toHaveAttribute('href', `/v1/checkpoints/${versions[0].id}/download.zip`)
  const downloading = page.waitForEvent('download')
  await link.click()
  const first = await downloading
  expect(first.suggestedFilename()).toContain(`checkpoint-c1-${versions[0].id.slice(0, 8)}`)
  expect(await first.failure()).toBeNull()
  expect((await readFile((await first.path())!)).subarray(0, 2).toString()).toBe('PK')

  await page.getByRole('combobox', { name: 'Viewed checkpoint' }).selectOption(versions[1].id)
  await expect(link).toBeVisible()
  await expect(link).toHaveAttribute('href', `/v1/checkpoints/${versions[1].id}/download.zip`)
  const secondDownload = page.waitForEvent('download')
  await link.click()
  const second = await secondDownload
  expect(second.suggestedFilename()).toContain(`checkpoint-c2-${versions[1].id.slice(0, 8)}`)
  expect(await second.failure()).toBeNull()
  await page.getByRole('tab', { name: 'Overview', exact: true }).click()
  await expect(page.getByRole('link', { name: 'Download zip', exact: true })).toHaveAttribute(
    'href',
    `/v1/checkpoints/${versions[1].id}/download.zip`,
  )
  await page.setViewportSize({ width: 390, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
})
