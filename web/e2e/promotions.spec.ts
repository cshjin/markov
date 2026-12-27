import { expect, test } from '@playwright/test'
import AxeBuilder from '@axe-core/playwright'
import { createHash } from 'node:crypto'

const headers = { 'X-Markov-Client': 'web' }

function canonicalJson(value: unknown): string {
  if (Array.isArray(value)) {
    return '[' + value.map((item) => canonicalJson(item)).join(',') + ']'
  }
  if (value !== null && typeof value === 'object') {
    const entries = Object.entries(value as Record<string, unknown>).sort(([a], [b]) =>
      a < b ? -1 : a > b ? 1 : 0,
    )
    return '{' + entries.map(([k, v]) => `${JSON.stringify(k)}:${canonicalJson(v)}`).join(',') + '}'
  }
  return JSON.stringify(value)
}

function sha256Hex(text: string): string {
  return createHash('sha256').update(text, 'utf8').digest('hex')
}

test('promoted local exploration renders local_origin provenance badge, hash, evidence, and passes WCAG 2.1 AA', async ({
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
      data: { tenant_id: projects[0].tenant_id, name: 'Local promotion E2E' },
    })
  ).json()

  await page.evaluate(({ key, id }) => localStorage.setItem(key, id), {
    key: `markov.project.${me.user.id}`,
    id: project.id,
  })

  const fileContent = '# Local Benchmark\nAdaptive backoff reduced retries by 42%.\n'
  const fileBytes = Buffer.byteLength(fileContent, 'utf8')
  const fileSha = sha256Hex(fileContent)
  const summary = 'Promoted from a personal local exploration for team review.'
  const manifest = {
    base_checkpoint_id: null,
    base_commit: '',
    coverage: 'selected_files',
    deleted_paths: [],
    files: [
      {
        kind: 'document',
        mode: '100644',
        path: 'benchmark.md',
        sha256: fileSha,
        size: fileBytes,
      },
    ],
    findings: ['Adaptive backoff reduced duplicate retries by 42%.'],
    repository: '',
    risks: ['Only tested on synthetic local traces.'],
    schema_version: '1.0',
    source_task_id: null,
    summary,
    title: 'Local adaptive backoff c1',
    total_bytes: Buffer.byteLength(summary, 'utf8') + fileBytes,
  }
  const sourceSha256 = sha256Hex(canonicalJson(manifest))
  const evDetails = {
    duration_seconds: 1.8,
    model: 'local-runner-v1',
    provider: 'openai',
  }
  const evSha256 = sha256Hex(canonicalJson(evDetails))

  const bundle = {
    source_instance_id: 'personal:e2e-laptop-01',
    source_workspace_id: 'localws000000000000000000000e2e1',
    title: 'Adaptive backoff study',
    goal: 'Evaluate local retry backoff before team adoption.',
    visibility: 'project',
    member_ids: [],
    tags: ['promoted'],
    checkpoints: [
      {
        source_checkpoint_id: 'localcp000000000000000000000e2e1',
        source_sequence: 1,
        title: 'Local adaptive backoff c1',
        summary,
        files: [
          {
            path: 'benchmark.md',
            content: fileContent,
            mode: '100644',
            kind: 'document',
            sha256: fileSha,
          },
        ],
        deleted_paths: [],
        repository: '',
        base_commit: '',
        coverage: 'selected_files',
        findings: ['Adaptive backoff reduced duplicate retries by 42%.'],
        risks: ['Only tested on synthetic local traces.'],
        source_sha256: sourceSha256,
      },
    ],
    decisions: [
      {
        source_decision_id: 'localdec00000000000000000000e2e1',
        source_checkpoint_id: 'localcp000000000000000000000e2e1',
        title: 'Keep exponential cap at 30s',
        rationale: 'Balanced recovery latency and load locally.',
        source_accepted_checkpoint: true,
      },
    ],
    evidence: [
      {
        source_evidence_id: 'localev000000000000000000000e2e1',
        source_checkpoint_id: 'localcp000000000000000000000e2e1',
        kind: 'model_analysis',
        trust: 'self_reported',
        title: 'Local trace analysis',
        summary: 'Local analysis reported 42% fewer retries.',
        details: evDetails,
        source_sha256: evSha256,
      },
    ],
    agent_mappings: [],
    excluded_summary: {
      unselected_checkpoints: 2,
      private_sessions_excluded: true,
      credentials_excluded: true,
      excluded_items: ['Local credentials and runner tokens', 'Private OpenCode sessions'],
    },
  }

  const previewResp = await page.request.post(`/v1/projects/${project.id}/promotions/preview`, {
    headers,
    data: bundle,
  })
  expect(previewResp.ok()).toBeTruthy()
  const preview = await previewResp.json()
  expect(preview.preview_sha256).toHaveLength(64)

  const promoResp = await page.request.post(`/v1/projects/${project.id}/promotions`, {
    headers: { ...headers, 'Idempotency-Key': `e2e-promo-${project.id}` },
    data: { ...bundle, preview_sha256: preview.preview_sha256 },
  })
  expect(promoResp.status()).toBe(201)
  const promoted = await promoResp.json()
  const workspaceId = promoted.workspace.id

  // Open the promoted exploration in the browser.
  await page.goto(`/explorations/${workspaceId}`)
  await expect(
    page.getByRole('heading', { name: 'Adaptive backoff study', exact: true }),
  ).toBeVisible()
  await expect(page.locator('.workspace-eyebrow').getByText('Promoted from local')).toBeVisible()

  const overviewStrip = page.getByRole('region', { name: 'Local promotion provenance' })
  await expect(overviewStrip).toBeVisible()
  await expect(overviewStrip).toContainText('personal:e2e-laptop-01')
  await expect(overviewStrip).toContainText('local c1')
  await expect(overviewStrip).toContainText(sourceSha256.slice(0, 16))

  // Axe WCAG 2.1 AA check on Overview.
  const overviewAxe = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
    .analyze()
  expect(
    overviewAxe.violations
      .filter((v) => ['critical', 'serious'].includes(v.impact ?? ''))
      .map((v) => ({ rule: v.id, targets: v.nodes.map((n) => n.target) })),
  ).toEqual([])

  // Switch to Checkpoints tab and verify full immutable local_origin provenance & SHA-256!
  await page.getByRole('tab', { name: /Checkpoints/ }).click()
  const provenanceBox = page.getByRole('region', { name: 'Local origin provenance' })
  await expect(provenanceBox).toBeVisible()
  await expect(provenanceBox).toContainText('personal:e2e-laptop-01')
  await expect(provenanceBox).toContainText('localws000000000000000000000e2e1')
  await expect(provenanceBox).toContainText('local c1')
  await expect(provenanceBox).toContainText(sourceSha256)
  await expect(provenanceBox).toContainText(
    /promotion does not imply team acceptance or independent verification/i,
  )

  const checkpointsAxe = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
    .analyze()
  expect(
    checkpointsAxe.violations
      .filter((v) => ['critical', 'serious'].includes(v.impact ?? ''))
      .map((v) => ({ rule: v.id, targets: v.nodes.map((n) => n.target) })),
  ).toEqual([])

  // Switch to Evidence tab and verify promoted evidence card renders with preserved trust!
  await page.getByRole('tab', { name: /Evidence/ }).click()
  await expect(page.getByText('Local trace analysis')).toBeVisible()
  await expect(page.locator('.evidence-card').getByText('self reported')).toBeVisible()
  await expect(page.locator('.evidence-card').getByText('Promoted from local')).toBeVisible()

  const evidenceAxe = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
    .analyze()
  expect(
    evidenceAxe.violations
      .filter((v) => ['critical', 'serious'].includes(v.impact ?? ''))
      .map((v) => ({ rule: v.id, targets: v.nodes.map((n) => n.target) })),
  ).toEqual([])

  // Export includes promotion link and local_origin provenance.
  const exported = await (await page.request.get(`/v1/workspaces/${workspaceId}/export`)).json()
  expect(exported.promotion.source_instance_id).toBe('personal:e2e-laptop-01')
  expect(exported.checkpoints[0].local_origin.source_sha256).toBe(sourceSha256)

  expect(errors).toEqual([])
})
