import { expect, test } from '@playwright/test'

test('search opens the exact checkpoint, message, and task behind each hit', async ({ page }) => {
  const api = page.request
  const apiGet = async (path: string) => (await api.get(`/v1${path}`)).json()
  const apiPost = async (path: string, data: unknown, key?: string) => {
    const headers: Record<string, string> = { 'X-Markov-Client': 'web' }
    if (key) headers['Idempotency-Key'] = key
    const res = await api.post(`/v1${path}`, { headers, data })
    return res
  }
  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()
  const projects = await apiGet('/projects')
  const project = await apiGet(`/projects/${projects[0].id}`)
  const workspace = project.workspaces.find(
    (item: { title: string }) => item.title === 'Rethinking the task scheduler',
  )
  const state = await apiGet(`/workspaces/${workspace.id}`)
  const earlier = state.checkpoints.find((item: { sequence: number }) => item.sequence === 1)
  await page.keyboard.press('Control+k')
  await page
    .getByRole('textbox', { name: 'Search shared work' })
    .fill('Start with a durable handoff')
  await page
    .getByRole('dialog')
    .getByRole('button', { name: /Start with a durable handoff/ })
    .click()
  await expect(page.getByRole('combobox', { name: 'Viewed checkpoint' })).toHaveValue(earlier.id)

  const marker = `archived_search_${Date.now()}`
  const createdMessage = await apiPost(
    `/workspaces/${workspace.id}/messages`,
    { body: marker, checkpoint_id: earlier.id },
    crypto.randomUUID(),
  )
  expect(createdMessage.ok()).toBeTruthy()
  const message = await createdMessage.json()
  // Exercise the documented pagination boundary: the search target is not in the
  // workspace's most-recent message payload, but its actual API record exists.
  // Snapshot the payload before installing the route; the handler only serves the
  // snapshot, so it never makes a request that would re-enter this route.
  const redacted = await apiGet(`/workspaces/${workspace.id}`)
  redacted.messages = redacted.messages.filter((item: { id: string }) => item.id !== message.id)
  await page.route(
    (url) => url.pathname === `/v1/workspaces/${workspace.id}`,
    async (route) => {
      await route.fulfill({ contentType: 'application/json', body: JSON.stringify(redacted) })
    },
  )
  await page.keyboard.press('Control+k')
  await page.getByRole('textbox', { name: 'Search shared work' }).fill(marker)
  await page
    .getByRole('dialog')
    .getByRole('button', { name: new RegExp(marker) })
    .click()
  await expect(
    page
      .getByRole('dialog', { name: 'Shared discussion message' })
      .getByText(marker, { exact: true }),
  ).toBeVisible()
  await expect(page).toHaveURL(new RegExp(`message=${message.id}`))
  await page.getByRole('dialog').getByRole('button', { name: 'Close dialog' }).click()

  const taskTitle = `search_task_${Date.now()}`
  const requested = await apiPost(
    `/workspaces/${workspace.id}/requests`,
    {
      title: taskTitle,
      body: 'Review this selected checkpoint.',
      checkpoint_id: earlier.id,
      target_kind: 'agent',
      target_id: project.agents[0].id,
    },
    crypto.randomUUID(),
  )
  expect(requested.ok()).toBeTruthy()
  const task = (await requested.json()).task
  await page.keyboard.press('Control+k')
  await page.getByRole('textbox', { name: 'Search shared work' }).fill(taskTitle)
  await page
    .getByRole('dialog')
    .getByRole('button', { name: new RegExp(taskTitle) })
    .click()
  await expect(page).toHaveURL(new RegExp(`task=${task.id}`))
  await expect(
    page.getByRole('dialog').getByRole('heading', { name: taskTitle, exact: true }),
  ).toBeVisible()
  // A wait-driven refresh can still be passing through the stub when the test ends.
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})
