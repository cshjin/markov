import { expect, test } from '@playwright/test'
import AxeBuilder from '@axe-core/playwright'

const headers = { 'X-Markov-Client': 'web' }

test('per-agent hosted model profiles, owner_only teammate approval gate, provenance, and WCAG AA', async ({
  page,
  browser,
}) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))

  // Verify /v1/config exposes safe model_profiles without credentials or URLs.
  await page.goto('/')
  const configRes = await page.request.get('/v1/config')
  expect(configRes.ok()).toBeTruthy()
  const configText = await configRes.text()
  expect(configText).not.toContain('api_key')
  expect(configText).not.toContain('base_url')
  const config = JSON.parse(configText) as {
    model_profiles: { key: string; label: string; model_name: string; max_tokens: number }[]
  }
  expect(config.model_profiles.map((p) => p.key)).toEqual(expect.arrayContaining(['gemma', 'qwen']))

  // Sign in as John (demo owner) and create a clean project + invite Jane.
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()

  const jinMe = await (await page.request.get('/v1/me')).json()
  const jinProjects = await (await page.request.get('/v1/projects')).json()
  const project = await (
    await page.request.post('/v1/projects', {
      headers,
      data: { tenant_id: jinProjects[0].tenant_id, name: 'Model Profiles & Policy' },
    })
  ).json()
  const invite = await (
    await page.request.post(`/v1/projects/${project.id}/invitations`, { headers, data: {} })
  ).json()

  // Jane signs into a separate browser context and accepts the invitation.
  const janeContext = await browser.newContext({ viewport: { width: 1440, height: 1000 } })
  const janePage = await janeContext.newPage()
  janePage.on('pageerror', (error) => errors.push(`jane: ${error.message}`))
  try {
    await janePage.goto('/')
    await janePage.getByRole('button', { name: /Or join as Jane Doe/ }).click()
    await expect(
      janePage.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
    ).toBeVisible()
    const accepted = await janePage.request.post('/v1/invitations/accept', {
      headers,
      data: { token: invite.token },
    })
    expect(accepted.ok()).toBeTruthy()
    const janeMe = await (await janePage.request.get('/v1/me')).json()

    // Switch John to the new project and create two hosted agents via Team UI.
    await page.evaluate(({ key, id }) => localStorage.setItem(key, id), {
      key: `markov.project.${jinMe.user.id}`,
      id: project.id,
    })
    await page.goto('/team')
    await expect(page.getByRole('heading', { name: 'People & agents' })).toBeVisible()

    // Create Lead agent with gemma profile and owner_only policy.
    await page.getByRole('button', { name: 'Add your agent', exact: true }).first().click()
    const createDialog = page.getByRole('dialog')
    await createDialog.getByLabel('Agent name').fill('Gemma Lead')
    await createDialog.getByLabel('@handle').fill('gemma-lead')
    await expect(createDialog.getByLabel('Hosted model profile')).toBeVisible()
    await createDialog.getByLabel('Hosted model profile').selectOption('gemma')
    await createDialog.getByLabel('Accepting work').selectOption('owner_only')

    // WCAG 2.1 AA check on AgentModal.
    const modalAxe = await new AxeBuilder({ page })
      .include('dialog[open]')
      .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
      .analyze()
    expect(
      modalAxe.violations
        .filter((v) => ['critical', 'serious'].includes(v.impact ?? ''))
        .map((v) => ({ rule: v.id, targets: v.nodes.map((n) => n.target) })),
    ).toEqual([])

    await createDialog.getByRole('button', { name: 'Create agent identity' }).click()
    const leadCard = page.locator('.agent-card').filter({ hasText: '@gemma-lead' })
    await expect(leadCard.getByText('profile: gemma')).toBeVisible()
    await expect(leadCard.getByText('Automatic for owner; approval for teammates')).toBeVisible()
    await expect(leadCard.getByText(/Gemma 4 31B \(Hosted\)/)).toBeVisible()

    // Create Critic agent with qwen profile and owner_only policy.
    await page.getByRole('button', { name: 'Add your agent', exact: true }).first().click()
    const criticDialog = page.getByRole('dialog')
    await criticDialog.getByLabel('Agent name').fill('Qwen Critic')
    await criticDialog.getByLabel('@handle').fill('qwen-critic')
    await criticDialog.getByLabel('Hosted model profile').selectOption('qwen')
    await criticDialog.getByLabel('Accepting work').selectOption('owner_only')
    await criticDialog.getByRole('button', { name: 'Create agent identity' }).click()
    await expect(
      page.locator('.agent-card').filter({ hasText: '@qwen-critic' }).getByText('profile: qwen'),
    ).toBeVisible()

    // WCAG 2.1 AA check on Team page with model profile badges & policy labels.
    const teamAxe = await new AxeBuilder({ page })
      .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
      .analyze()
    expect(
      teamAxe.violations
        .filter((v) => ['critical', 'serious'].includes(v.impact ?? ''))
        .map((v) => ({ rule: v.id, targets: v.nodes.map((n) => n.target) })),
    ).toEqual([])

    const projectState = await (await page.request.get(`/v1/projects/${project.id}`)).json()
    const leadAgent = projectState.agents.find((a: { handle: string }) => a.handle === 'gemma-lead')
    const criticAgent = projectState.agents.find(
      (a: { handle: string }) => a.handle === 'qwen-critic',
    )
    expect(leadAgent.model_profile).toBe('gemma')
    expect(leadAgent.policy).toBe('owner_only')
    expect(criticAgent.model_profile).toBe('qwen')
    expect(criticAgent.policy).toBe('owner_only')

    // Create an exploration with a published checkpoint.
    const workspace = await (
      await page.request.post(`/v1/projects/${project.id}/workspaces`, {
        headers,
        data: {
          title: 'Multi-model review space',
          goal: 'Verify heterogeneous hosted profiles and owner_only approval.',
        },
      })
    ).json()
    const draft = await (
      await page.request.post(`/v1/workspaces/${workspace.id}/checkpoint-drafts`, {
        headers,
        data: {
          title: 'Initial spec',
          summary: 'Draft for multi-model review.',
          files: [{ path: 'spec.md', content: '# Spec\nVerify lease recovery.' }],
        },
      })
    ).json()
    await page.request.post(`/v1/checkpoint-drafts/${draft.draft.id}/publish`, {
      headers,
      data: { manifest_sha256: draft.draft.manifest_sha256 },
    })

    // Owner (John) files a peer review using both owner_only agents -> auto-accepts and runs!
    await page.goto(`/explorations/${workspace.id}`)
    await expect(page.getByRole('heading', { name: workspace.title, exact: true })).toBeVisible()
    await page.getByRole('button', { name: 'Ask an agent', exact: true }).click()
    const johnReqDialog = page.getByRole('dialog')
    await johnReqDialog.getByLabel('Ask an agent').selectOption(leadAgent.id)
    await johnReqDialog.getByLabel('Request title').fill('John heterogeneous peer review')
    await johnReqDialog
      .getByLabel('Goal & expected outcome')
      .fill('Critique spec.md across gemma and qwen.')
    await johnReqDialog.getByRole('radio', { name: 'Peer review', exact: true }).click()
    await johnReqDialog.getByLabel('Peer reviewer').selectOption(criticAgent.id)
    await johnReqDialog.getByRole('button', { name: 'Hand off work' }).click()

    // Wait for completion in TaskDrawer and verify per-seat model provenance!
    const drawer = page.getByRole('dialog')
    await expect(drawer.getByText('Deterministic test response')).toBeVisible()
    const seatCalls = drawer.getByLabel('Seat model provenance')
    await expect(seatCalls).toBeVisible()
    await expect(seatCalls).toContainText('gemma')
    await expect(seatCalls).toContainText('qwen')
    await expect(seatCalls).toContainText('google/gemma-4-31B-it')
    await expect(seatCalls).toContainText('Qwen/Qwen3-235B-A22B')

    const drawerAxe = await new AxeBuilder({ page })
      .include('dialog[open]')
      .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
      .analyze()
    expect(
      drawerAxe.violations
        .filter((v) => ['critical', 'serious'].includes(v.impact ?? ''))
        .map((v) => ({ rule: v.id, targets: v.nodes.map((n) => n.target) })),
    ).toEqual([])

    // Close drawer and verify Discussion messages show per-seat model/profile badges.
    await drawer.getByRole('button', { name: 'Close' }).click()
    const discussion = page.locator('.message-list')
    await expect(discussion.getByText(/qwen · deterministic-v1/)).toBeVisible()
    await expect(discussion.getByText(/gemma · deterministic-v1/).first()).toBeVisible()

    // Teammate (Jane) requests John's owner_only @gemma-lead -> MUST require John's approval,
    // and John's owner_only @qwen-critic MUST NOT appear in Jane's secondary peer picker!
    await janePage.evaluate(({ key, id }) => localStorage.setItem(key, id), {
      key: `markov.project.${janeMe.user.id}`,
      id: project.id,
    })
    await janePage.goto(`/explorations/${workspace.id}`)
    await expect(
      janePage.getByRole('heading', { name: workspace.title, exact: true }),
    ).toBeVisible()
    await janePage.getByRole('button', { name: 'Ask an agent', exact: true }).click()
    const janeReqDialog = janePage.getByRole('dialog')
    await janeReqDialog.getByLabel('Ask an agent').selectOption(leadAgent.id)
    await expect(
      janeReqDialog.getByText(/wait for the agent owner’s exact approval before running/i),
    ).toBeVisible()
    const janePattern = janeReqDialog.getByRole('radiogroup', { name: 'Collaboration pattern' })
    await janePattern.locator('button', { hasText: 'Peer review' }).click()
    await expect(
      janeReqDialog.getByLabel('Peer reviewer').locator(`option[value="${criticAgent.id}"]`),
    ).toHaveCount(0)
    await janePattern.locator('button', { hasText: 'Solo' }).click()
    await janeReqDialog.getByLabel('Request title').fill('Jane requests owner_only agent')
    await janeReqDialog
      .getByLabel('Goal & expected outcome')
      .fill('Please review spec.md for Jane.')
    await janeReqDialog.getByRole('button', { name: 'Hand off work' }).click()

    // Jane sees approval_required with the frozen model profile and owner-only approval note.
    const janeDrawer = janePage.getByRole('dialog')
    await expect(janeDrawer.getByText('A precise approval. A clear boundary.')).toBeVisible()
    await expect(janeDrawer.getByText('gemma · google/gemma-4-31B-it')).toBeVisible()
    await expect(
      janeDrawer.getByText('This approval belongs to the named agent owner.'),
    ).toBeVisible()
    const janeTaskId = new URL(janePage.url()).searchParams.get('task')!
    expect(janeTaskId).toBeTruthy()

    // John opens Jane's pending task, checks WCAG AA on approval panel, and approves it!
    await page.goto(`/explorations/${workspace.id}?task=${janeTaskId}`)
    const jinApprovalDrawer = page.getByRole('dialog')
    await expect(jinApprovalDrawer.getByText('gemma · google/gemma-4-31B-it')).toBeVisible()
    const approvalAxe = await new AxeBuilder({ page })
      .include('dialog[open]')
      .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
      .analyze()
    expect(
      approvalAxe.violations
        .filter((v) => ['critical', 'serious'].includes(v.impact ?? ''))
        .map((v) => ({ rule: v.id, targets: v.nodes.map((n) => n.target) })),
    ).toEqual([])
    await jinApprovalDrawer.getByRole('button', { name: 'Approve this action' }).click()
    await expect(jinApprovalDrawer.getByText('Deterministic test response')).toBeVisible()
    await expect(jinApprovalDrawer.getByLabel('Seat model provenance')).toContainText('gemma')
  } finally {
    await janeContext.close()
  }

  expect(errors).toEqual([])
})
