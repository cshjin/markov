import { expect, test } from '@playwright/test'

test('Rune PostMessage bridge becomes ready lazily and Use in my session preserves published provenance', async ({
  page,
}) => {
  await page.addInitScript(() => {
    const w = window as Window & {
      opencode?: { postMessage(payload: unknown): void }
      __markovRpc?: unknown[]
    }
    w.__markovRpc = []
    w.opencode = {
      postMessage(payload: unknown) {
        const request = payload as {
          channel?: string
          id?: string
          method?: string
          payload?: unknown
        }
        if (request.channel !== 'markovstudio:desktop' || !request.id || !request.method) return
        w.__markovRpc!.push({ method: request.method, payload: request.payload })
        const data =
          request.method === 'context'
            ? {
                location: { id: 'personal', kind: 'personal', name: 'Local' },
                runtime: 'sidecar',
                runtimeName: null,
                session: { title: 'Rune session', workspace: null },
                jobs: [],
              }
            : request.method === 'attach'
              ? { attached: true }
              : null
        window.setTimeout(() => {
          window.dispatchEvent(
            new CustomEvent('opencode:message', {
              detail: {
                channel: 'markovstudio:desktop:reply',
                id: request.id,
                ok: true,
                data,
              },
            }),
          )
        }, 10)
      },
    }
    window.setTimeout(() => window.dispatchEvent(new Event('markov:ready')), 100)
  })

  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()
  const headers = { 'X-Markov-Client': 'web' }
  const projectsResponse = await page.request.get('/v1/projects', { headers })
  expect(projectsResponse.ok()).toBeTruthy()
  const projects = await projectsResponse.json()
  const project = projects[0]
  expect(project).toBeTruthy()
  const projectState = await (
    await page.request.get(`/v1/projects/${project.id}`, { headers })
  ).json()
  const workspace = projectState.workspaces.find(
    (item: { title: string }) => item.title === 'Rethinking the task scheduler',
  )
  expect(workspace).toBeTruthy()
  const state = await (await page.request.get(`/v1/workspaces/${workspace.id}`, { headers })).json()
  const task = state.tasks.find((item: { status: string }) => item.status === 'succeeded')
  expect(task).toBeTruthy()

  await page.goto(`/explorations/${workspace.id}?tab=discussion&task=${task.id}`)
  const drawer = page.getByRole('dialog', { name: 'The handoff, in detail.' })
  await expect(drawer).toBeVisible()
  const attach = drawer.getByRole('button', { name: 'Use in my session' })
  await expect(attach).toBeVisible()
  await expect(attach).toBeEnabled()
  await attach.click()

  await expect
    .poll(async () =>
      page.evaluate(() =>
        (
          window as Window & { __markovRpc?: { method: string; payload: unknown }[] }
        ).__markovRpc?.some((item) => item.method === 'attach'),
      ),
    )
    .toBe(true)
  const attachment = await page.evaluate(
    () =>
      (
        window as Window & { __markovRpc?: { method: string; payload: unknown }[] }
      ).__markovRpc?.find((item) => item.method === 'attach')?.payload,
  )
  expect(attachment).toMatchObject({
    workspace: workspace.id,
    kind: 'task',
    target: task.id,
    label: task.title,
  })
  const methods = await page.evaluate(() =>
    (window as Window & { __markovRpc?: { method: string }[] }).__markovRpc?.map(
      (item) => item.method,
    ),
  )
  expect(methods).toContain('context')
  expect(methods).toContain('attach')
})
