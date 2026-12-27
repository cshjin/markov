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

  // Also verify acp_read approval panel warning and absence of forbidden copy + axe check!
  const readReq = await (
    await page.request.post(`/v1/workspaces/${workspace.id}/requests`, {
      headers: { ...headers, 'Idempotency-Key': `acp-read-e2e-${workspace.id}` },
      data: {
        title: 'Inspect proposal via acp_read',
        body: 'Review proposal.md read-only.',
        checkpoint_id: draft.draft.id
          ? (await (await page.request.get(`/v1/workspaces/${workspace.id}`)).json()).workspace
              .current_checkpoint_id
          : '',
        target_kind: 'agent',
        target_id: agent.id,
        kind: 'analysis',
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
