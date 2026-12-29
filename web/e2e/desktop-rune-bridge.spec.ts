import { expect, test } from '@playwright/test'

test('Rune PostMessage bridge activates after post-load CDP injection, hides Sign out, and preserves published provenance', async ({
  page,
}) => {
  const installRuneBridge = async () => {
    await page.evaluate(() => {
      const w = window as Window & {
        opencode?: { postMessage(payload: unknown): void }
        __markovRpc?: unknown[]
      }
      w.__markovRpc = []
      // Simulate markov:ready arriving BEFORE BRIDGE_INSTALL_JS defines window.opencode.postMessage.
      window.dispatchEvent(
        new CustomEvent('opencode:message', { detail: { channel: 'markov:ready' } }),
      )
      window.setTimeout(() => {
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
      }, 60)
    })
  }

  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()

  // Before Rune injects its bridge, the standard web Sign out button is visible.
  await expect(page.getByRole('button', { name: 'Sign out' })).toBeVisible()
  await installRuneBridge()
  // Once Rune's CDP bridge arrives post-load, Shell reactively hides Sign out so the user
  // cannot revoke the desktop-owned bearer token.
  await expect(page.getByRole('button', { name: 'Sign out' })).toHaveCount(0)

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
  await installRuneBridge()
  await expect(page.getByRole('button', { name: 'Sign out' })).toHaveCount(0)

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
