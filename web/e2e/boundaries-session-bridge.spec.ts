import AxeBuilder from '@axe-core/playwright'
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'

const headers = { 'X-Markov-Client': 'web' }

async function expectNoSeriousA11yViolations(page: Page, scope?: string) {
  const builder = new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
  if (scope) builder.include(scope)
  const results = await builder.analyze()
  const serious = results.violations
    .filter((v) => v.impact === 'serious' || v.impact === 'critical')
    .map((v) => ({ rule: v.id, impact: v.impact, nodes: v.nodes.map((n) => n.target.join(' ')) }))
  expect(serious).toEqual([])
}

test('agent boundaries UI, guided Connect existing session / runner dialog, session bridge badges, context-sharing approval, and WCAG 2.1 AA', async ({
  page,
  browser,
}) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))

  const suffix = Date.now().toString(36)
  const ownerHandle = `bown${suffix}`
  const mateHandle = `bmate${suffix}`
  const agentHandle = `scoped-${suffix}`

  // Register isolated owner and create a project + exploration + checkpoint.
  const regOwner = await page.request.post('/v1/auth/register', {
    headers,
    data: {
      email: `${ownerHandle}@example.org`,
      password: 'correct-horse-2026',
      name: 'Ada Lovelace',
      handle: ownerHandle,
      team_name: `Boundaries Team ${suffix}`,
    },
  })
  expect(regOwner.ok(), await regOwner.text()).toBeTruthy()
  const ownerMe = await (await page.request.get('/v1/me')).json()
  const teamId = ownerMe.teams[0].id as string

  const project = await (
    await page.request.post('/v1/projects', {
      headers,
      data: { tenant_id: teamId, name: `Boundaries Lab ${suffix}` },
    })
  ).json()

  const invite = await (
    await page.request.post(`/v1/projects/${project.id}/invitations`, { headers, data: {} })
  ).json()

  const ws = await (
    await page.request.post(`/v1/projects/${project.id}/workspaces`, {
      headers,
      data: {
        title: 'Boundary review space',
        goal: 'Verify server-enforced boundaries and context-sharing approvals.',
      },
    })
  ).json()

  const draft = (
    await (
      await page.request.post(`/v1/workspaces/${ws.id}/checkpoint-drafts`, {
        headers,
        data: {
          title: 'Initial docs',
          summary: 'Docs snapshot.',
          files: [{ path: 'docs/arch.md', content: '# Architecture\nKeep private chats local.\n' }],
        },
      })
    ).json()
  ).draft
  const cp = await (
    await page.request.post(`/v1/checkpoint-drafts/${draft.id}/publish`, {
      headers,
      data: { manifest_sha256: draft.manifest_sha256 },
    })
  ).json()

  // Register teammate in a second browser context and accept invitation.
  const mateContext = await browser.newContext({ viewport: { width: 1440, height: 1000 } })
  const matePage = await mateContext.newPage()
  matePage.on('pageerror', (e) => errors.push(`mate: ${e.message}`))

  try {
    const regMate = await matePage.request.post('/v1/auth/register', {
      headers,
      data: {
        email: `${mateHandle}@example.org`,
        password: 'correct-horse-2026',
        name: 'Alan Turing',
        handle: mateHandle,
        team_name: `Mate Team ${suffix}`,
      },
    })
    expect(regMate.ok(), await regMate.text()).toBeTruthy()
    const acceptRes = await matePage.request.post('/v1/invitations/accept', {
      headers,
      data: { token: invite.token },
    })
    expect(acceptRes.ok(), await acceptRes.text()).toBeTruthy()

    // Select the isolated project and navigate to People & agents.
    await page.goto('/')
    await page.evaluate(({ key, id }) => localStorage.setItem(key, id), {
      key: `markov.project.${ownerMe.user.id}`,
      id: project.id,
    })
    await page.goto('/team')
    await expect(page.getByRole('heading', { name: 'People & agents' })).toBeVisible()

    // 1. Create an agent with custom server-enforced boundaries via AgentModal.
    await page.getByRole('button', { name: 'Add your agent', exact: true }).first().click()
    const createDialog = page.getByRole('dialog')
    await createDialog.getByLabel('Agent name').fill('Scoped OpenCode Agent')
    await createDialog.getByLabel('@handle').fill(agentHandle)
    await createDialog.getByLabel('Where will it work?').selectOption('opencode')
    await createDialog.getByLabel('Accepting work').selectOption('auto')

    // Expand Agent boundaries disclosure and configure settings (including a comma in filename!).
    await createDialog.locator('summary', { hasText: 'Agent boundaries' }).click()
    await createDialog.getByLabel('Analyze', { exact: true }).check()
    await createDialog.getByLabel('Max output tokens').fill('4096')
    await createDialog.getByLabel('Max runtime seconds').fill('120')
    await createDialog.getByLabel(/Allow secondary review seats/).uncheck()
    await createDialog.getByLabel(/Allow standing requests/).uncheck()
    // Verify >30 patterns validation shows visible inline alert and disables submit (S3).
    await createDialog
      .getByLabel('Allowed file path globs')
      .fill(Array.from({ length: 31 }, (_, i) => `docs/file_${i}.md`).join('\n'))
    await expect(createDialog.getByRole('alert')).toContainText('31 path patterns')
    await expect(createDialog.getByRole('button', { name: 'Create agent identity' })).toBeDisabled()

    await createDialog
      .getByLabel('Allowed file path globs')
      .fill('docs/**\ndocs/report,2026_very_long_reflow_check_filename.md')
    await createDialog.getByLabel('Scope note').fill('Review architecture docs only.')

    // WCAG 2.1 AA check on AgentModal with boundaries expanded.
    await expectNoSeriousA11yViolations(page, 'dialog[open]')

    await createDialog.getByRole('button', { name: 'Create agent identity' }).click()

    const agentCard = page.locator('.agent-card').filter({ hasText: `@${agentHandle}` })
    await expect(agentCard).toBeVisible()
    await expect(agentCard.getByText('Analysis only')).toBeVisible()
    // B3: OpenCode agents display honest provider-managed ceiling label (not request-enforced).
    await expect(
      agentCard.getByText('Provider-managed (configured ceiling: 4096 tok; not request-enforced)'),
    ).toBeVisible()
    await expect(agentCard.getByText('Max 120s')).toBeVisible()
    await expect(agentCard.getByText('No secondary seats')).toBeVisible()
    await expect(agentCard.getByText('No standing rules')).toBeVisible()
    await expect(
      agentCard.getByText('Paths: docs/**, docs/report,2026_very_long_reflow_check_filename.md'),
    ).toBeVisible()
    await expect(agentCard.getByText('Review architecture docs only.')).toBeVisible()

    const projectState = await (await page.request.get(`/v1/projects/${project.id}`)).json()
    const createdAgent = projectState.agents.find(
      (item: { handle: string }) => item.handle === agentHandle,
    )
    expect(createdAgent).toBeTruthy()
    expect(createdAgent.boundaries.allowed_paths).toEqual([
      'docs/**',
      'docs/report,2026_very_long_reflow_check_filename.md',
    ])

    // 2. Open the guided "Connect existing session / runner" modal and verify S4 & S7.
    await page.getByRole('button', { name: 'Connect existing session / runner' }).click()
    const connectDialog = page.getByRole('dialog')
    await expect(
      connectDialog.getByRole('heading', { name: 'Connect an existing session or runner.' }),
    ).toBeVisible()
    // Tab 1: Live OpenCode session uses stable agent ID and live-updating Session ID input.
    await expect(connectDialog.getByText(/markov session list-opencode/)).toBeVisible()
    await expect(
      connectDialog.getByText(
        new RegExp(`markov session connect --agent ${createdAgent.id} --session <SESSION_ID>`),
      ),
    ).toBeVisible()
    await connectDialog.getByLabel('Local OpenCode session ID (optional)').fill('ses_live_99')
    await expect(
      connectDialog.getByText(
        new RegExp(`markov session connect --agent ${createdAgent.id} --session ses_live_99`),
      ),
    ).toBeVisible()
    await expect(
      connectDialog.getByText(/Private OpenCode conversations stay strictly local/),
    ).toBeVisible()
    await expectNoSeriousA11yViolations(page, 'dialog[open]')

    // S7: Keyboard ArrowRight moves from Tab 1 to Tab 2 (Coding agent CLI ACP).
    const opencodeTab = connectDialog.getByRole('tab', { name: /Live OpenCode session/ })
    await opencodeTab.focus()
    await page.keyboard.press('ArrowRight')
    const acpTab = connectDialog.getByRole('tab', { name: /Coding agent CLI \(ACP\)/ })
    await expect(acpTab).toHaveAttribute('aria-selected', 'true')
    await expect(connectDialog.getByText('opencode acp')).toBeVisible()
    await expect(connectDialog.getByText('claude-agent-acp')).toBeVisible()
    await expect(connectDialog.getByText('codex-acp')).toBeVisible()
    await expect(connectDialog.getByText('gemini --acp')).toBeVisible()
    // S4: ACP command uses stable agent ID AND --profiles ./acp.toml.
    await expect(
      connectDialog.getByText(
        new RegExp(`markov runner enroll-acp .*--agent ${createdAgent.id} --profiles ./acp.toml`),
      ),
    ).toBeVisible()

    // Tab 3: Outbound model / recipe runner
    await page.keyboard.press('ArrowRight')
    await expect(
      connectDialog.getByRole('button', { name: 'Create one-use authorization' }),
    ).toBeVisible()
    await connectDialog.getByRole('button', { name: 'Done' }).click()

    // 3. Attach a live SessionBridge via API and verify badge, effective policy label & Disconnect.
    const bridgeRes = await page.request.post(`/v1/agents/${createdAgent.id}/session-bridges`, {
      headers,
      data: {
        runtime_kind: 'opencode',
        session_ref: 'ses_ui_bridge_1',
        session_title: 'Local architecture notes',
        context_sharing_default: 'shared_only',
      },
    })
    expect(bridgeRes.ok(), await bridgeRes.text()).toBeTruthy()

    await page.reload()
    await expect(
      agentCard.getByText('Live opencode session · Local architecture notes'),
    ).toBeVisible()
    await expect(
      agentCard.getByText('Owner approval required for teammates (live session connected)'),
    ).toBeVisible()
    await expect(agentCard.getByRole('button', { name: 'Disconnect' })).toBeVisible()

    // WCAG 2.1 AA check on Team page with boundary pills & live session badge.
    await expectNoSeriousA11yViolations(page)

    // S7: WCAG 1.4.10 narrow 320px viewport reflow check (zero horizontal overflow on long path pill).
    await page.setViewportSize({ width: 320, height: 900 })
    const overflow320 = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    )
    expect(overflow320).toBeLessThanOrEqual(1)
    await page.setViewportSize({ width: 1440, height: 1000 })

    // 4. Teammate sends a question to the session-bridged agent -> enters approval_required.
    const mateReq = await matePage.request.post(`/v1/workspaces/${ws.id}/requests`, {
      headers: { ...headers, 'Idempotency-Key': `e2e-bridge-req-${suffix}` },
      data: {
        title: 'Question for live OpenCode session',
        body: 'Does docs/arch.md cover private-session boundaries clearly?',
        checkpoint_id: cp.id,
        target_kind: 'agent',
        target_id: createdAgent.id,
        kind: 'analysis',
      },
    })
    expect(mateReq.ok(), await mateReq.text()).toBeTruthy()
    const taskId = (await mateReq.json()).task.id as string

    // 5. Owner opens exploration & checks WorkspaceOrg popover boundaries + live session indicator,
    //    then opens TaskDrawer and approves with explicit owner-approved context excerpt.
    await page.goto(`/explorations/${ws.id}`)
    const orgSection = page.locator('.workspace-org')
    await expect(orgSection).toBeVisible()
    await orgSection.getByRole('button', { name: new RegExp(`@${agentHandle}`) }).click()
    const orgPopover = orgSection.locator('.org-agent-popover')
    await expect(orgPopover).toBeVisible()
    await expect(
      orgPopover.getByText('Live session connected · owner approval required'),
    ).toBeVisible()
    await expect(orgPopover.getByText('Analysis only')).toBeVisible()
    await expect(orgPopover.getByText('Review architecture docs only.')).toBeVisible()

    await page.goto(`/explorations/${ws.id}?task=${taskId}`)
    const drawer = page.getByRole('dialog')
    await expect(
      drawer.getByRole('heading', { name: 'A precise approval. A clear boundary.' }),
    ).toBeVisible()
    await expect(drawer.getByText('AGENT BOUNDARIES')).toBeVisible()
    await expect(drawer.getByText('Analysis only')).toBeVisible()
    // B3: Honest provider-managed token note inside TaskDrawer approval panel.
    await expect(
      drawer.getByText(/Output token ceiling is provider-managed \(configured ceiling: 4096 tok/),
    ).toBeVisible()
    await expect(drawer.getByText('Context sharing for this answer')).toBeVisible()
    await expect(drawer.getByLabel(/Shared checkpoint only \(recommended/)).toBeChecked()

    await drawer.getByLabel(/Include an explicit context excerpt from my session/).check()
    const approveBtn = drawer.getByRole('button', { name: 'Approve this action' })
    await expect(approveBtn).toBeDisabled()

    await drawer
      .getByLabel('Owner-approved context excerpt')
      .fill('Approved note: our local benchmark confirmed 12ms p95.')
    await expect(approveBtn).toBeEnabled()

    // WCAG 2.1 AA check on TaskDrawer with boundaries & context-sharing approval controls.
    await expectNoSeriousA11yViolations(page, 'dialog[open]')

    await approveBtn.click()
    await expect(drawer.getByText('Owner-approved session excerpt')).toBeVisible()

    const approvedTask = await (await page.request.get(`/v1/tasks/${taskId}`)).json()
    expect(approvedTask.status).toBe('queued')
    expect(approvedTask.approval.context_sharing).toBe('owner_approved_excerpt')
    expect(approvedTask.approval.approved_context_excerpt).toContain('12ms p95')

    // 6. Disconnect the live session from the agent card on /team.
    await page.goto('/team')
    const cardAfter = page.locator('.agent-card').filter({ hasText: `@${agentHandle}` })
    await cardAfter.getByRole('button', { name: 'Disconnect' }).click()
    await expect(
      cardAfter.getByText('Live opencode session · Local architecture notes'),
    ).toHaveCount(0)
  } finally {
    await mateContext.close()
  }

  expect(errors).toEqual([])
})
