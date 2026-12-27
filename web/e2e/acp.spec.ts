import { expect, test } from '@playwright/test'
import AxeBuilder from '@axe-core/playwright'
import { createHash } from 'node:crypto'

const headers = { 'X-Markov-Client': 'web' }

test('ACP agent creation, approval boundary warnings, result display, and accessibility', async ({
  page,
}) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))

  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()

  const me = await (await page.request.get('/v1/me')).json()
  const projects = await (await page.request.get('/v1/projects')).json()
  const project = await (
    await page.request.post('/v1/projects', {
      headers,
      data: { tenant_id: projects[0].tenant_id, name: 'ACP browser boundary' },
    })
  ).json()

  // Switch active project in the app and create an ACP agent via the Team UI.
  await page.evaluate(({ key, id }) => localStorage.setItem(key, id), {
    key: `markov.project.${me.user.id}`,
    id: project.id,
  })
  await page.goto('/team')
  await expect(page.getByRole('heading', { name: 'People & agents' })).toBeVisible()
  await page.getByRole('button', { name: 'Add your agent', exact: true }).first().click()
  const createDialog = page.getByRole('dialog')
  await createDialog.getByLabel('Agent name').fill('Claude ACP')
  await createDialog.getByLabel('@handle').fill('claude-acp')
  await createDialog.getByLabel('Where will it work?').selectOption('acp')
  await expect(createDialog.getByLabel('Accepting work')).toHaveValue('manual')
  await expect(createDialog.getByLabel('Accepting work')).toBeDisabled()
  await createDialog.getByRole('button', { name: 'Create agent identity' }).click()
  await expect(page.getByText('ACP coding agent', { exact: true })).toBeVisible()

  const projectState = await (await page.request.get(`/v1/projects/${project.id}`)).json()
  const agent = projectState.agents.find((item: { handle: string }) => item.handle === 'claude-acp')
  expect(agent).toBeTruthy()
  expect(agent.execution_mode).toBe('acp')
  expect(agent.policy).toBe('manual')

  // Create an imported skill and bind it to the ACP agent.
  const skillText = '# Review checklist\nInspect every error path.'
  const skillSha = createHash('sha256').update(skillText).digest('hex')
  const skill = await (
    await page.request.post(`/v1/projects/${project.id}/skills`, {
      headers,
      data: {
        handle: 'imported-check',
        title: 'Imported checklist',
        content: skillText,
        provenance: {
          kind: 'imported',
          source_url: 'https://example.org/check/SKILL.md',
          commit: '1234567',
          sha256: skillSha,
        },
      },
    })
  ).json()
  expect(
    (
      await page.request.put(`/v1/agents/${agent.id}/skills`, {
        headers,
        data: { bindings: [{ skill_id: skill.id, version_id: null, required: true }] },
      })
    ).ok(),
  ).toBeTruthy()

  // Enroll an ACP runner with both acp_read and acp_execute profiles.
  const enrollment = await (
    await page.request.post(`/v1/agents/${agent.id}/enrollments`, { headers })
  ).json()
  const enrolled = await (
    await page.request.post('/v1/runners/enroll', {
      headers,
      data: {
        enrollment_token: enrollment.enrollment_token,
        name: 'Workstation ACP',
        platform: 'Linux x86_64',
        adapter: 'acp',
        acp_profiles: [
          {
            name: 'claude_read',
            operation: 'acp_read',
            argv: ['claude-agent-acp'],
            version_probe: ['claude-agent-acp', '--version'],
            version_output: 'claude-agent-acp 1.0.0',
            timeout_seconds: 300,
            env_allowlist: ['ANTHROPIC_API_KEY'],
            config_env: { CLAUDE_CONFIG_DIR: '/srv/markov-claude' },
            default_read: true,
          },
          {
            name: 'claude_exec',
            operation: 'acp_execute',
            argv: ['claude-agent-acp', '--mode', 'exec'],
            version_probe: ['claude-agent-acp', '--version'],
            version_output: 'claude-agent-acp 1.0.0',
            timeout_seconds: 600,
            env_allowlist: ['ANTHROPIC_API_KEY'],
            config_env: { CLAUDE_CONFIG_DIR: '/srv/markov-claude' },
            policy: {
              command_prefixes: [['pytest'], ['python', '-m', 'pytest']],
              write_patterns: ['out/**', 'src/*.py'],
              network: false,
            },
          },
        ],
      },
    })
  ).json()
  expect(enrolled.runner.adapter).toBe('acp')

  // Create an exploration with a published checkpoint.
  const workspace = await (
    await page.request.post(`/v1/projects/${project.id}/workspaces`, {
      headers,
      data: {
        title: 'ACP approval exploration',
        goal: 'Verify ACP approval panel details and warnings.',
      },
    })
  ).json()
  const draft = await (
    await page.request.post(`/v1/workspaces/${workspace.id}/checkpoint-drafts`, {
      headers,
      data: {
        title: 'Initial code',
        summary: 'Draft proposal for ACP review.',
        files: [{ path: 'proposal.md', content: '# Proposal\nCheck recovery.' }],
      },
    })
  ).json()
  await page.request.post(`/v1/checkpoint-drafts/${draft.draft.id}/publish`, {
    headers,
    data: { manifest_sha256: draft.draft.manifest_sha256 },
  })

  // Submit an acp_execute task through the request dialog.
  await page.goto(`/explorations/${workspace.id}`)
  await expect(page.getByRole('heading', { name: workspace.title, exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Ask an agent', exact: true }).click()
  let dialog = page.getByRole('dialog')
  await dialog.getByLabel('What do you need?').selectOption('experiment')
  await dialog.getByLabel('Ask an agent').selectOption(agent.id)
  await dialog.getByLabel('Request title').fill('Run pytest via ACP')
  await dialog.getByLabel('Goal & expected outcome').fill('Run tests and write out/report.txt.')
  await dialog
    .getByLabel('Enrolled ACP execute profile')
    .selectOption(`${enrolled.runner.id}:claude_exec`)
  await expect(dialog.getByText(/nothing is sandboxed/i)).toBeVisible()
  await dialog.getByRole('button', { name: 'Hand off work' }).click()

  // Inspect the ACP execute approval panel in TaskDrawer.
  dialog = page.getByRole('dialog')
  const boundary = dialog.getByLabel('ACP approval boundary')
  await expect(boundary).toBeVisible()
  await expect(dialog.getByText('This grants no local filesystem or shell access')).toHaveCount(0)
  await expect(dialog.getByText('Analysis only')).toHaveCount(0)
  await expect(boundary).toContainText('acp_execute')
  await expect(boundary).toContainText('claude-agent-acp')
  await expect(boundary).toContainText('ANTHROPIC_API_KEY')
  await expect(boundary).toContainText('CLAUDE_CONFIG_DIR')
  await expect(boundary).toContainText('pytest')
  await expect(boundary).toContainText('out/**')
  await expect(boundary).toContainText('proposal.md')
  await expect(boundary).toContainText('imported-check@v1')
  await expect(boundary).toContainText('Imported (untrusted text)')
  await expect(boundary).toContainText(/commands and edits are chosen by a model/i)
  await expect(boundary).toContainText(/nothing is sandboxed/i)

  // WCAG AA axe check on the acp_execute approval dialog.
  const execAxe = await new AxeBuilder({ page })
    .include('dialog[open]')
    .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
    .analyze()
  expect(
    execAxe.violations
      .filter((v) => ['critical', 'serious'].includes(v.impact ?? ''))
      .map((v) => ({ rule: v.id, targets: v.nodes.map((n) => n.target) })),
  ).toEqual([])

  // Approve, claim, and submit an acp_execute result with a changed file.
  await dialog.getByRole('button', { name: 'Approve this action' }).click()
  const taskId = new URL(page.url()).searchParams.get('task')!
  const runnerHeaders = { Authorization: `Bearer ${enrolled.token}` }
  const claimed = await (
    await page.request.post(`/v1/runners/${enrolled.runner.id}/claim`, { headers: runnerHeaders })
  ).json()
  expect(claimed.task.id).toBe(taskId)
  const op = claimed.context.manifest.operation
  const submitted = await page.request.post(
    `/v1/tasks/${taskId}/attempts/${claimed.attempt.id}/result`,
    {
      headers: runnerHeaders,
      data: {
        epoch: claimed.attempt.epoch,
        input_manifest_sha256: claimed.context.manifest_sha256,
        result: {
          summary: 'Completed ACP execution and wrote out/report.txt.',
          citations: ['proposal.md'],
          unknowns: [],
          evidence: {
            operation: op.kind,
            profile_name: op.profile_name,
            profile_sha256: op.profile_sha256,
            argv: op.argv,
            stop_reason: 'end_turn',
          },
          files: [{ path: 'out/report.txt', content: 'All checks passed.\n' }],
        },
      },
    },
  )
  expect(submitted.ok()).toBeTruthy()

  // Result must NEVER show "Analysis only", and must show published changed files!
  await expect(dialog.getByText('Completed ACP execution and wrote out/report.txt.')).toBeVisible()
  await expect(dialog.getByText('Analysis only')).toHaveCount(0)
  await expect(
    dialog.getByText(
      'ACP coding agent (acp_execute) · self-reported execution · validation not run',
    ),
  ).toBeVisible()
  await expect(dialog.getByText('Changed files published')).toBeVisible()
  await expect(dialog.getByRole('button', { name: /out\/report\.txt/ })).toBeVisible()

  // Also verify acp_read follow-up approval panel warning, L7 summary exclusion from
  // "Files to materialize", and absence of forbidden copy + axe check!
  const readReq = await (
    await page.request.post(`/v1/workspaces/${workspace.id}/requests`, {
      headers: { ...headers, 'Idempotency-Key': `acp-read-e2e-${workspace.id}` },
      data: {
        title: 'Inspect proposal via acp_read',
        body: 'Review proposal.md and prior output read-only.',
        checkpoint_id: draft.draft.id
          ? (await (await page.request.get(`/v1/workspaces/${workspace.id}`)).json()).workspace
              .current_checkpoint_id
          : '',
        target_kind: 'agent',
        target_id: agent.id,
        kind: 'analysis',
        source_task_id: taskId,
      },
    })
  ).json()
  await page.goto(`/explorations/${workspace.id}?task=${readReq.task.id}`)
  const readDialog = page.getByRole('dialog')
  const readBoundary = readDialog.getByLabel('ACP approval boundary')
  await expect(readBoundary).toBeVisible()
  await expect(readDialog.getByText('This grants no local filesystem or shell access')).toHaveCount(
    0,
  )
  await expect(readDialog.getByText('Analysis only')).toHaveCount(0)
  await expect(readBoundary).toContainText('acp_read')
  await expect(readBoundary).toContainText('proposal.md')
  await expect(readBoundary).toContainText(`results/${taskId}/files/out/report.txt`)
  // L7: prompt-only prior result summary must NOT appear under "Files to materialize".
  await expect(readBoundary).not.toContainText(`results/${taskId.slice(0, 8)}.md`)
  await expect(readBoundary).toContainText(
    /read-only by policy and detection, not by OS isolation/i,
  )
  const readAxe = await new AxeBuilder({ page })
    .include('dialog[open]')
    .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
    .analyze()
  expect(
    readAxe.violations
      .filter((v) => ['critical', 'serious'].includes(v.impact ?? ''))
      .map((v) => ({ rule: v.id, targets: v.nodes.map((n) => n.target) })),
  ).toEqual([])
  expect(errors).toEqual([])
})

test('ACP Team readiness, M6 explicit-profile guard, M5 fleet read picker, and L2 continuation notice', async ({
  page,
}) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))

  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()

  const me = await (await page.request.get('/v1/me')).json()
  const projects = await (await page.request.get('/v1/projects')).json()
  const project = await (
    await page.request.post('/v1/projects', {
      headers,
      data: { tenant_id: projects[0].tenant_id, name: 'ACP review polish' },
    })
  ).json()
  await page.evaluate(({ key, id }) => localStorage.setItem(key, id), {
    key: `markov.project.${me.user.id}`,
    id: project.id,
  })
  const workspace = await (
    await page.request.post(`/v1/projects/${project.id}/workspaces`, {
      headers,
      data: { title: 'ACP polish space', goal: 'Test Team, Fleet, M6, and L2 UX.' },
    })
  ).json()
  const draft1 = await (
    await page.request.post(`/v1/workspaces/${workspace.id}/checkpoint-drafts`, {
      headers,
      data: {
        title: 'CP1',
        summary: 'First snapshot',
        files: [{ path: 'proposal.md', content: 'Version 1' }],
      },
    })
  ).json()
  const cp1 = await (
    await page.request.post(`/v1/checkpoint-drafts/${draft1.draft.id}/publish`, {
      headers,
      data: { manifest_sha256: draft1.draft.manifest_sha256 },
    })
  ).json()

  const agent = await (
    await page.request.post('/v1/agents', {
      headers,
      data: {
        project_id: project.id,
        name: 'Multi ACP',
        handle: 'multi-acp',
        execution_mode: 'acp',
      },
    })
  ).json()
  await page.request.patch(`/v1/agents/${agent.id}`, {
    headers,
    data: { policy: 'auto' },
  })

  async function enrollOne(name: string, profiles: Record<string, unknown>[]) {
    const enr = await (
      await page.request.post(`/v1/agents/${agent.id}/enrollments`, { headers })
    ).json()
    return (
      await page.request.post('/v1/runners/enroll', {
        headers,
        data: {
          enrollment_token: enr.enrollment_token,
          name,
          platform: 'Linux',
          adapter: 'acp',
          acp_profiles: profiles,
        },
      })
    ).json()
  }

  const r1 = await enrollOne('Runner One', [
    {
      name: 'default_r',
      operation: 'acp_read',
      argv: ['fake-acp'],
      version_probe: ['fake-acp', '--version'],
      version_output: '1.0',
      default_read: true,
    },
    {
      name: 'alt_r',
      operation: 'acp_read',
      argv: ['fake-acp', '--alt'],
      version_probe: ['fake-acp', '--version'],
      version_output: '1.0',
      default_read: false,
    },
  ])
  const r1Headers = { Authorization: `Bearer ${r1.token}` }

  // L4: When all profiles on online ACP runner are auth_required, Team MUST NOT say "Ready for work"!
  await page.request.post(`/v1/runners/${r1.runner.id}/heartbeat`, {
    headers: r1Headers,
    data: { acp_profile_statuses: { default_r: 'auth_required', alt_r: 'auth_required' } },
  })
  await page.goto('/team')
  const card = page.locator('.agent-card').filter({ hasText: '@multi-acp' })
  await expect(card.getByText('Sign-in required on runner')).toBeVisible()
  await expect(card.getByText('Ready for work')).toHaveCount(0)

  // Restore both profiles -> Team now says "Ready for work".
  await page.request.post(`/v1/runners/${r1.runner.id}/heartbeat`, {
    headers: r1Headers,
    data: { acp_profile_statuses: { default_r: 'ready', alt_r: 'ready' } },
  })
  await page.reload()
  await expect(card.getByText('Ready for work')).toBeVisible()

  // M6: Complete a task with explicit `alt_r`, publish CP2 (triggering drift), flip `alt_r` to
  // auth_required while `default_r` stays ready, then click Re-run -> MUST keep submit disabled
  // and warn instead of silently falling back to `default_r`!
  const altTask = (
    await (
      await page.request.post(`/v1/workspaces/${workspace.id}/requests`, {
        headers: { ...headers, 'Idempotency-Key': `m6-alt-${workspace.id}` },
        data: {
          title: 'Alt read task',
          body: 'Use alt_r explicitly.',
          checkpoint_id: cp1.id,
          target_kind: 'agent',
          target_id: agent.id,
          kind: 'analysis',
          runner_id: r1.runner.id,
          acp_profile: 'alt_r',
        },
      })
    ).json()
  ).task
  const work = await (
    await page.request.post(`/v1/runners/${r1.runner.id}/claim`, { headers: r1Headers })
  ).json()
  // Also ask a human clarification from this task so we can test L2 continuation_notice!
  const clarification = (
    await (
      await page.request.post(`/v1/tasks/${altTask.id}/attempts/${work.attempt.id}/messages`, {
        headers: r1Headers,
        data: {
          epoch: work.attempt.epoch,
          body: 'Need clarification before continuing.',
          to: { kind: 'human', id: me.user.id },
          kind: 'clarification',
        },
      })
    ).json()
  ).request
  const op = work.context.manifest.operation
  await page.request.post(`/v1/tasks/${altTask.id}/attempts/${work.attempt.id}/result`, {
    headers: r1Headers,
    data: {
      epoch: work.attempt.epoch,
      input_manifest_sha256: work.context.manifest_sha256,
      result: {
        summary: 'Done with alt_r.',
        citations: ['proposal.md'],
        unknowns: [],
        evidence: {
          operation: op.kind,
          profile_name: op.profile_name,
          profile_sha256: op.profile_sha256,
          argv: op.argv,
        },
      },
    },
  })
  const draft2 = await (
    await page.request.post(`/v1/workspaces/${workspace.id}/checkpoint-drafts`, {
      headers,
      data: {
        title: 'CP2',
        summary: 'Changed proposal',
        files: [{ path: 'proposal.md', content: 'Version 2' }],
      },
    })
  ).json()
  await page.request.post(`/v1/checkpoint-drafts/${draft2.draft.id}/publish`, {
    headers,
    data: { manifest_sha256: draft2.draft.manifest_sha256 },
  })
  await page.request.post(`/v1/runners/${r1.runner.id}/heartbeat`, {
    headers: r1Headers,
    data: { acp_profile_statuses: { default_r: 'ready', alt_r: 'auth_required' } },
  })
  // M4: While project/runner details are still loading, rerun submission MUST stay blocked!
  let releaseProject!: () => void
  const projectGate = new Promise<void>((resolve) => {
    releaseProject = resolve
  })
  let resolveContinued!: () => void
  const projectContinued = new Promise<void>((resolve) => {
    resolveContinued = resolve
  })
  let interceptedOnce = false
  await page.route(`**/v1/projects/${project.id}`, async (route) => {
    if (!interceptedOnce) {
      interceptedOnce = true
      await projectGate
      await route.continue()
      resolveContinued()
      return
    }
    await route.continue()
  })
  await page.goto(`/explorations/${workspace.id}?task=${altTask.id}`)
  await page
    .getByRole('dialog')
    .getByRole('region', { name: 'Input drift' })
    .getByRole('button', { name: 'Re-run on c2' })
    .click()
  const rerunDialog = page.getByRole('dialog')
  await expect(rerunDialog.getByText(/Loading ACP runners and enrolled profiles/i)).toBeVisible()
  await expect(rerunDialog.getByRole('button', { name: 'Hand off work' })).toBeDisabled()
  releaseProject()
  await projectContinued
  await page.unroute(`**/v1/projects/${project.id}`)
  await expect(
    rerunDialog.getByText(/selected ACP read profile is no longer ready or enrolled/i),
  ).toBeVisible()
  await expect(rerunDialog.getByRole('button', { name: 'Hand off work' })).toBeDisabled()

  // L2: Flip both profiles to auth_required, answer the clarification request in HumanRequestDialog,
  // and verify the continuation_notice is visibly displayed instead of closing silently!
  await page.request.post(`/v1/runners/${r1.runner.id}/heartbeat`, {
    headers: r1Headers,
    data: { acp_profile_statuses: { default_r: 'auth_required', alt_r: 'auth_required' } },
  })
  await page.goto(`/explorations/${workspace.id}?request=${clarification.id}`)
  const reqDialog = page.getByRole('dialog')
  await reqDialog.getByLabel('Your response').fill('Proceed when runner signs back in.')
  await reqDialog.getByRole('button', { name: 'Share response' }).click()
  await expect(
    reqDialog.getByText(/no continuation task was filed because no active ACP runner/i),
  ).toBeVisible()
  await reqDialog.getByRole('button', { name: 'Done' }).click()

  // M5: Enroll a second ACP runner (making default read ambiguous!), add agent to a Fleet,
  // and select an explicit per-target ACP read profile in Fleet analysis delegation!
  await page.request.post(`/v1/runners/${r1.runner.id}/heartbeat`, {
    headers: r1Headers,
    data: { acp_profile_statuses: { default_r: 'ready', alt_r: 'ready' } },
  })
  const r2 = await enrollOne('Runner Two', [
    {
      name: 'r2_default',
      operation: 'acp_read',
      argv: ['fake-acp'],
      version_probe: ['fake-acp', '--version'],
      version_output: '1.0',
      default_read: true,
    },
  ])
  const fleet = await (
    await page.request.post('/v1/fleets', {
      headers,
      data: { project_id: project.id, handle: 'acp-fleet', name: 'ACP Fleet' },
    })
  ).json()
  await page.request.post(`/v1/fleets/${fleet.id}/members`, {
    headers,
    data: { agent_id: agent.id },
  })
  await page.goto(`/fleets/${fleet.id}?workspace=${workspace.id}`)
  await page.getByRole('button', { name: 'Delegate work' }).click()
  const fleetDialog = page.getByRole('dialog')
  await fleetDialog.getByLabel(/@multi-acp/).check()
  await fleetDialog.getByLabel('Fleet request title').fill('Fleet ACP analysis')
  await fleetDialog.getByLabel('Fleet goal & expected outcome').fill('Analyze via Runner Two.')
  // Without selecting a profile across two ambiguous default-read runners, submit stays disabled!
  await expect(fleetDialog.getByRole('button', { name: 'Hand off to fleet' })).toBeDisabled()
  await fleetDialog
    .getByLabel('ACP read profile for @multi-acp')
    .selectOption(`${r2.runner.id}:r2_default`)
  await expect(fleetDialog.getByRole('button', { name: 'Hand off to fleet' })).toBeEnabled()
  await fleetDialog.getByRole('button', { name: 'Hand off to fleet' }).click()
  await expect(fleetDialog.getByText(/1 handoff\(s\) recorded/i)).toBeVisible()
  const fleetTasks = await (
    await page.request.get(`/v1/fleets/${fleet.id}/tasks?workspace_id=${workspace.id}`)
  ).json()
  const createdFleetTask = await (await page.request.get(`/v1/tasks/${fleetTasks[0].id}`)).json()
  expect(createdFleetTask.manifest.operation.runner_id).toBe(r2.runner.id)
  expect(createdFleetTask.manifest.operation.profile_name).toBe('r2_default')
  expect(errors).toEqual([])
})
