import AxeBuilder from '@axe-core/playwright'
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'

async function expectAccessible(page: Page, selector: string) {
  const result = await new AxeBuilder({ page })
    .include(selector)
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
    .analyze()
  expect(
    result.violations
      .filter((v) => ['critical', 'serious'].includes(v.impact ?? ''))
      .map((v) => ({ rule: v.id, targets: v.nodes.map((n) => n.target) })),
  ).toEqual([])
}

test('section-targeted edit renders inline DiffViewer in TaskDrawer, publishes via draft review, enforces stale guard, and passes Axe WCAG 2.1 AA', async ({
  page,
}) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))

  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()

  const headers = { 'X-Markov-Client': 'web' }
  const projects = await (await page.request.get('/v1/projects')).json()
  const projectResp = await page.request.post('/v1/projects', {
    headers,
    data: { tenant_id: projects[0].tenant_id, name: `Section drafting ${Date.now()}` },
  })
  expect(projectResp.ok()).toBeTruthy()
  const project = await projectResp.json()

  const agentResp = await page.request.post('/v1/agents', {
    headers,
    data: {
      project_id: project.id,
      name: 'Section editor',
      handle: 'section-editor',
      execution_mode: 'hosted',
      policy: 'auto',
    },
  })
  expect(agentResp.ok()).toBeTruthy()

  const wsResp = await page.request.post(`/v1/projects/${project.id}/workspaces`, {
    headers,
    data: {
      title: 'Section drafting review',
      goal: 'Review proposed section edits with a diff before publishing a new checkpoint.',
    },
  })
  expect(wsResp.ok()).toBeTruthy()
  const workspace = await wsResp.json()

  const originalDesign = [
    '# Scheduler recovery',
    'Line 2: lease duration defaults to 30 seconds.',
    'Line 3: expired leases transition to reconciling.',
    'Line 4: uncertain outcomes await human confirmation.',
    'Line 5: keep this footer unchanged.',
    '',
  ].join('\n')
  const untouchedNotes = 'Secondary file that must stay byte-identical.\n'

  const c1DraftResp = await page.request.post(`/v1/workspaces/${workspace.id}/checkpoint-drafts`, {
    headers,
    data: {
      title: 'Initial recovery draft',
      summary: 'Two files ready for section-level editing.',
      files: [
        { path: 'design.md', content: originalDesign, kind: 'document' },
        { path: 'notes.txt', content: untouchedNotes, kind: 'document' },
      ],
    },
  })
  expect(c1DraftResp.ok()).toBeTruthy()
  const c1Draft = (await c1DraftResp.json()).draft
  const c1Pub = await page.request.post(`/v1/checkpoint-drafts/${c1Draft.id}/publish`, {
    headers,
    data: { manifest_sha256: c1Draft.manifest_sha256 },
  })
  expect(c1Pub.ok()).toBeTruthy()
  const c1 = await c1Pub.json()
  const designArtifact = c1.artifacts.find((a: { path: string }) => a.path === 'design.md')
  expect(designArtifact).toBeTruthy()

  // Navigate to the exploration and open NewRequestModal via "Ask an agent".
  await page.goto(`/explorations/${workspace.id}`)
  await expect(
    page.getByRole('heading', { name: 'Section drafting review', exact: true }),
  ).toBeVisible()
  await page.getByRole('button', { name: 'Ask an agent' }).click()

  const requestModal = page.getByRole('dialog')
  await expect(requestModal).toBeVisible()
  await requestModal.getByLabel('Request title').fill('Clarify lease reconciliation lines')
  await requestModal
    .getByLabel('Goal & expected outcome')
    .fill('Make explicit that uncertain work is never automatically repeated.')
  await requestModal.getByLabel('Target section (optional)').selectOption(designArtifact.id)
  await requestModal.getByLabel('Start line').fill('2')
  await requestModal.getByLabel('End line').fill('4')
  await requestModal.getByLabel('Section heading (optional)').fill('Lease invariants')
  await expectAccessible(page, 'dialog[open]')

  await requestModal.getByRole('button', { name: 'Hand off work' }).click()

  // TaskDrawer opens automatically; wait for the hosted mock worker to complete and render Proposed section edit.
  const drawer = page.getByRole('dialog')
  await expect(drawer).toBeVisible()
  await expect(
    drawer.getByRole('heading', { name: 'Clarify lease reconciliation lines' }),
  ).toBeVisible()

  const proposedPanel = drawer.getByRole('region', { name: 'Proposed section edit' })
  await expect(proposedPanel).toBeVisible({ timeout: 15000 })
  await expect(proposedPanel).toContainText('Suggested edit — not published')
  await expect(proposedPanel).toContainText('design.md')
  await expect(proposedPanel).toContainText('L2–L4')
  await expect(proposedPanel).toContainText('Lease invariants')

  // Verify inline DiffViewer renders Unified and Split views inside TaskDrawer.
  const diffRegion = proposedPanel.getByRole('region', { name: 'Code diff viewer' })
  await expect(diffRegion).toBeVisible()
  await expect(diffRegion).toContainText('Revised section (L2–L4 (Lease invariants))')
  await proposedPanel.getByRole('button', { name: 'Split', exact: true }).click()
  await expect(proposedPanel.getByRole('button', { name: 'Split', exact: true })).toHaveAttribute(
    'aria-pressed',
    'true',
  )
  await proposedPanel.getByRole('button', { name: 'Unified', exact: true }).click()
  await expectAccessible(page, 'dialog[open]')

  const taskId = new URL(page.url()).searchParams.get('task')
  expect(taskId).toBeTruthy()

  // Click "Create draft checkpoint & review…" -> lands directly on Checkpoint Publish confirmation with diff.
  await proposedPanel.getByRole('button', { name: 'Create draft checkpoint & review…' }).click()
  const publishModal = page.getByRole('dialog')
  await expect(
    publishModal.getByRole('heading', { name: 'A checkpoint, ready to share.' }),
  ).toBeVisible()
  await expect(publishModal).toContainText('Draft preview — not yet published')
  await expect(publishModal).toContainText('IMMUTABLE MANIFEST · SHA-256')
  await expect(publishModal.getByRole('region', { name: 'Code diff viewer' })).toBeVisible()
  await expectAccessible(page, 'dialog[open]')

  // Confirm and publish the new immutable checkpoint c2!
  await publishModal.getByRole('button', { name: 'Publish checkpoint' }).click()
  await expect(publishModal).toHaveCount(0)

  // Verify c2 is published with ONLY the targeted lines changed and notes.txt preserved intact!
  const afterState = await (await page.request.get(`/v1/workspaces/${workspace.id}`)).json()
  expect(afterState.workspace.checkpoint_seq).toBe(2)
  const c2 = afterState.checkpoints.find((cp: { sequence: number }) => cp.sequence === 2)
  expect(c2).toBeTruthy()
  const c2DesignMeta = c2.artifacts.find((a: { path: string }) => a.path === 'design.md')
  const c2NotesMeta = c2.artifacts.find((a: { path: string }) => a.path === 'notes.txt')
  const c2Design = await (await page.request.get(`/v1/artifacts/${c2DesignMeta.id}`)).json()
  const c2Notes = await (await page.request.get(`/v1/artifacts/${c2NotesMeta.id}`)).json()

  expect(c2Design.content).toContain('# Scheduler recovery\n')
  expect(c2Design.content).toContain('Revised section (L2–L4 (Lease invariants))')
  expect(c2Design.content).toContain('Line 5: keep this footer unchanged.\n')
  expect(c2Notes.content).toBe(untouchedNotes)

  // Stale base artifact check in UI: reopening the original c1 task and clicking preview now shows 409 banner!
  await page.goto(`/explorations/${workspace.id}?tab=tasks&task=${taskId}`)
  const staleDrawer = page.getByRole('dialog')
  const stalePanel = staleDrawer.getByRole('region', { name: 'Proposed section edit' })
  await expect(stalePanel).toBeVisible()
  await stalePanel.getByRole('button', { name: 'Create draft checkpoint & review…' }).click()
  const alertBanner = stalePanel.getByRole('alert')
  await expect(alertBanner).toBeVisible()
  await expect(alertBanner).toContainText('Base file changed in a newer checkpoint')
  await expectAccessible(page, 'dialog[open]')

  expect(errors).toEqual([])
})
