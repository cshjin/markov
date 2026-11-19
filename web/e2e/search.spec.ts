import { expect, test } from '@playwright/test'

test('search opens the exact checkpoint, message, and task behind each hit', async ({ page }) => {
  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()
  const projects = await (await page.request.get('/v1/projects')).json()
  const project = await (await page.request.get(`/v1/projects/${projects[0].id}`)).json()
  const workspace = project.workspaces.find(
    (item: { title: string }) => item.title === 'Rethinking the task scheduler',
  )
  const state = await (await page.request.get(`/v1/workspaces/${workspace.id}`)).json()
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
  const createdMessage = await page.request.post(`/v1/workspaces/${workspace.id}/messages`, {
    headers: { 'X-Markov-Client': 'web', 'Idempotency-Key': crypto.randomUUID() },
    data: { body: marker, checkpoint_id: earlier.id },
  })
  expect(createdMessage.ok()).toBeTruthy()
  const message = await createdMessage.json()
  // Exercise the documented pagination boundary: the search target is not in
  // the workspace's most-recent message payload, but its actual API record exists.
  // Re-fetch the payload from inside the route instead of reusing the intercepted
  // response: Playwright disposes the intercepted body once handed back, so a
  // shared/live page re-request of this URL must be served from a fresh fetch.
  await page.route(
    (url) => url.pathname === `/v1/workspaces/${workspace.id}`,
    async (route) => {
      const data = await page.request
        .get(`/v1/workspaces/${workspace.id}`)
        .then((r) => r.json())
      data.messages = data.messages.filter((item: { id: string }) => item.id !== message.id)
      await route.fulfill({ json: data })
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
  const requested = await page.request.post(`/v1/workspaces/${workspace.id}/requests`, {
    headers: { 'X-Markov-Client': 'web', 'Idempotency-Key': crypto.randomUUID() },
    data: {
      title: taskTitle,
      body: 'Review this selected checkpoint.',
      checkpoint_id: earlier.id,
      target_kind: 'agent',
      target_id: project.agents[0].id,
    },
  })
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
})
