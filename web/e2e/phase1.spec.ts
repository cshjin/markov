import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'

const headers = { 'X-Markov-Client': 'web' }

async function demo(page: Page) {
  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()
}

test('agent cards show tagline, capabilities and frozen collaboration pattern', async ({
  page,
}) => {
  await demo(page)
  const projects = await (await page.request.get('/v1/projects')).json()
  const tenant = projects[0].tenant_id
  const project = await (
    await page.request.post('/v1/projects', {
      headers,
      data: { tenant_id: tenant, name: 'Card checks' },
    })
  ).json()
  const agent = await (
    await page.request.post('/v1/agents', {
      headers,
      data: {
        project_id: project.id,
        name: 'Card Agent',
        handle: 'card-agent',
        execution_mode: 'hosted',
        tagline: 'Reviews recovery logic and cites its sources',
        capabilities: ['recovery', 'sql', 'citations'],
      },
    })
  ).json()
  expect(agent.tagline).toBe('Reviews recovery logic and cites its sources')
  expect(agent.capabilities).toEqual(['recovery', 'sql', 'citations'])
  expect(agent.stats).toEqual({ tasks: 0, succeeded: 0, accepted: 0 })

  // Switch the shell to the newly created project, then open the people view.
  await page.goto('/')
  await page
    .getByRole('combobox', { name: 'Current project' })
    .selectOption({ label: 'Card checks' })
  await page.getByRole('link', { name: /People & agents/ }).click()
  await expect(page.getByText('Reviews recovery logic and cites its sources')).toBeVisible()
  await expect(page.getByText('citations')).toBeVisible()
})

test('roundtable pattern is selectable and recorded on the task', async ({ page }) => {
  await demo(page)
  const projects = await (await page.request.get('/v1/projects')).json()
  const tenant = projects[0].tenant_id
  const project = await (
    await page.request.post('/v1/projects', {
      headers,
      data: { tenant_id: tenant, name: 'Roundtable checks' },
    })
  ).json()
  for (const [name, handle] of [
    ['Lead Bot', 'roundtable-lead'],
    ['Second Look', 'roundtable-second'],
  ] as const) {
    await page.request.post('/v1/agents', {
      headers,
      data: {
        project_id: project.id,
        name,
        handle,
        execution_mode: 'hosted',
        policy: 'auto',
      },
    })
  }
  const workspace = await (
    await page.request.post(`/v1/projects/${project.id}/workspaces`, {
      headers,
      data: { title: 'Roundtable exploration', goal: 'Compare independent answers.' },
    })
  ).json()
  const draft = await (
    await page.request.post(`/v1/workspaces/${workspace.id}/checkpoint-drafts`, {
      headers,
      data: {
        title: 'Roundtable sources',
        summary: 'Nothing has been tested.',
        files: [{ path: 'proposal.md', content: 'Reconciliation before retry.' }],
      },
    })
  ).json()
  await page.request.post(`/v1/checkpoint-drafts/${draft.draft.id}/publish`, {
    headers,
    data: { manifest_sha256: draft.draft.manifest_sha256 },
  })
  await page.goto(`/explorations/${workspace.id}`)
  await page.getByRole('button', { name: 'Ask an agent', exact: true }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Request title').fill('Compare independent readings')
  await dialog
    .getByLabel('Goal & expected outcome')
    .fill('Three independent takes on the proposal.')
  await dialog.getByRole('radio', { name: 'Roundtable', exact: true }).click()
  await dialog.getByRole('checkbox').first().check()
  await dialog.getByRole('button', { name: 'Hand off work' }).click()
  await expect(page).toHaveURL(/task=/)
  await page.waitForTimeout(1500)
  const taskId = new URL(page.url()).searchParams.get('task')
  const task = await (await page.request.get(`/v1/tasks/${taskId}`)).json()
  expect(task.manifest.collaboration_mode).toBe('roundtable')
  expect(task.manifest.roundtable).toHaveLength(1)
  // The lead's draft, one member's answer and the synthesis.
  expect(task.manifest.limits.max_agent_rounds).toBe(3)
})

test('a message can carry an attachment that opens from the thread', async ({ page }) => {
  await demo(page)
  await page.getByRole('link', { name: /Rethinking the task scheduler/ }).click()
  await page.getByRole('tab', { name: 'Discussion' }).click()
  const fileInput = page.locator('.composer input[type="file"]')
  await fileInput.setInputFiles({
    name: 'note.txt',
    mimeType: 'text/plain',
    buffer: Buffer.from('attachment round trip'),
  })
  await expect(page.locator('.staged-attachments')).toContainText('note.txt')
  await page
    .getByRole('textbox', { name: 'Write a message or request' })
    .fill('Attachment attached.')
  await page.getByRole('button', { name: 'Send message', exact: true }).click()
  await expect(page.locator('.attachment-file').first()).toContainText('note.txt')
})
