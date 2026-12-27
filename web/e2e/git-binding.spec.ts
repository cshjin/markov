import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import AxeBuilder from '@axe-core/playwright'

async function enterDemo(page: Page) {
  await page.goto('/')
  await page.getByRole('button', { name: 'Explore the demo workspace' }).click()
  await expect(
    page.getByRole('heading', { name: /Good (morning|afternoon|evening)/ }),
  ).toBeVisible()
}

async function expectAccessible(page: Page, selector: string) {
  const result = await new AxeBuilder({ page })
    .include(selector)
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
    .analyze()
  expect(
    result.violations
      .filter((v) => ['critical', 'serious'].includes(v.impact ?? ''))
      .map((v) => ({ rule: v.id, targets: v.nodes.map((n) => n.target) })),
  ).toEqual([])
}

test('bind GitHub repo with branch and commit, verify header/artifact/comment line links, roving tabIndex, controlled line sync, generic Git remote, and Axe WCAG 2.1 AA', async ({
  page,
}) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))

  const commitSha = 'a1b2c3d4e5f6789012345678901234567890abcd'
  const genericSha = 'deadbeef1234567890abcdef1234567890abcdef'

  await enterDemo(page)
  await page.getByRole('link', { name: /Rethinking the task scheduler/ }).click()
  await expect(
    page.getByRole('heading', { name: 'Rethinking the task scheduler', exact: true }),
  ).toBeVisible()

  // 1. Bind a GitHub repo + branch + commit through the Exploration UI dialog
  await page.getByRole('button', { name: 'Bind Git repo' }).click()
  const bindDialog = page.getByRole('dialog', { name: 'Bind Git repository' })
  await expect(bindDialog).toBeVisible()
  await expectAccessible(page, 'dialog[open]')

  await bindDialog.getByLabel('Repository URL').fill('https://github.com/cshjin/markov')
  await bindDialog.getByLabel('Branch (optional)').fill('main')
  await bindDialog.getByLabel('Commit SHA (optional)').fill(commitSha)
  await bindDialog.getByRole('button', { name: 'Save Git binding' }).click()
  await expect(bindDialog).toBeHidden()

  // 2. Verify header Git bar + commit link + Axe WCAG 2.1 AA
  const gitBar = page.getByRole('region', { name: 'Git repository binding' })
  await expect(gitBar).toBeVisible()
  await expect(gitBar).toContainText('GitHub')
  await expect(gitBar).toContainText('cshjin/markov')
  await expect(gitBar).toContainText('main')
  const commitLink = gitBar.getByRole('link', { name: 'a1b2c3d' })
  await expect(commitLink).toHaveAttribute(
    'href',
    `https://github.com/cshjin/markov/commit/${commitSha}`,
  )
  await expect(commitLink).toHaveAttribute('target', '_blank')
  await expect(commitLink).toHaveAttribute('rel', /noopener/)
  await expectAccessible(page, '.git-header-bar')

  // 3. Open src/lease.py artifact dialog and verify file-level "View on GitHub" link
  await page.getByRole('button', { name: /src\/lease\.py/ }).click()
  const artifactDialog = page.getByRole('dialog', { name: 'src/lease.py' })
  await expect(artifactDialog).toBeVisible()

  const fileGitBar = artifactDialog.locator('.artifact-git-header')
  await expect(fileGitBar).toContainText('src/lease.py@a1b2c3d')
  const viewOnGithub = fileGitBar.getByRole('link', { name: 'View on GitHub' })
  await expect(viewOnGithub).toHaveAttribute(
    'href',
    `https://github.com/cshjin/markov/blob/${commitSha}/src/lease.py`,
  )
  await expect(viewOnGithub).toHaveAttribute('target', '_blank')

  // S8: Verify roving tabIndex on line-number gutter (exactly 1 tab stop!)
  const gutterTabStops = artifactDialog.locator('.artifact-line-no-btn[tabindex="0"]')
  await expect(gutterTabStops).toHaveCount(1)

  // S5: Reverse Shift-click anchors properly (click 6 -> Shift+click 2 -> Shift+click 8)
  await artifactDialog.getByRole('button', { name: 'Select line 6', exact: true }).click()
  await artifactDialog
    .getByRole('button', { name: 'Select line 2', exact: true })
    .click({ modifiers: ['Shift'] })
  await expect(artifactDialog.getByLabel('Start line (optional)')).toHaveValue('2')
  await expect(artifactDialog.getByLabel('End line (optional)')).toHaveValue('6')
  await artifactDialog
    .getByRole('button', { name: 'Select line 8', exact: true })
    .click({ modifiers: ['Shift'] })
  await expect(artifactDialog.getByLabel('Start line (optional)')).toHaveValue('6')
  await expect(artifactDialog.getByLabel('End line (optional)')).toHaveValue('8')

  // S5: Typing manually in Start/End line inputs updates highlight & GitHub line link!
  await artifactDialog.getByLabel('Start line (optional)').fill('1')
  await artifactDialog.getByLabel('End line (optional)').fill('2')
  await expect(fileGitBar).toContainText('src/lease.py@a1b2c3d#L1-L2')
  await expect(fileGitBar.getByRole('link', { name: /View on GitHub \(L1–L2\)/ })).toHaveAttribute(
    'href',
    `https://github.com/cshjin/markov/blob/${commitSha}/src/lease.py#L1-L2`,
  )

  // 4. Post a line-anchored comment: clears selection & shows "GitHub L1–L2" deep link + Axe AA
  await artifactDialog.getByLabel('Add a comment').fill('Check lines 1–2 on GitHub binding.')
  await artifactDialog.getByRole('button', { name: 'Post comment' }).click()

  await expect(artifactDialog.getByLabel('Start line (optional)')).toHaveValue('')
  await expect(artifactDialog.getByLabel('End line (optional)')).toHaveValue('')
  const commentCard = artifactDialog.locator('.artifact-comment-card', {
    hasText: 'Check lines 1–2 on GitHub binding.',
  })
  await expect(commentCard).toBeVisible()
  await expect(commentCard).toContainText('src/lease.py@a1b2c3d#L1-L2')
  const commentGithubLink = commentCard.getByRole('link', { name: 'GitHub L1–L2' })
  await expect(commentGithubLink).toHaveAttribute(
    'href',
    `https://github.com/cshjin/markov/blob/${commitSha}/src/lease.py#L1-L2`,
  )
  await expectAccessible(page, 'dialog[open]')

  await artifactDialog.getByRole('button', { name: 'Close dialog' }).click()
  await expect(artifactDialog).toBeHidden()

  // 5. Switch to a generic SSH Git remote and verify copyable Git ref without broken GitHub URLs
  await gitBar.getByRole('button', { name: 'Edit Git' }).click()
  const editDialog = page.getByRole('dialog', { name: 'Edit Git repository' })
  await expect(editDialog).toBeVisible()
  await editDialog.getByLabel('Repository URL').fill('git@git.internal.example:team/scheduler.git')
  await editDialog.getByLabel('Branch (optional)').fill('release/v1')
  await editDialog.getByLabel('Commit SHA (optional)').fill(genericSha)
  await editDialog.getByRole('button', { name: 'Save Git binding' }).click()
  await expect(editDialog).toBeHidden()

  await expect(gitBar).toContainText('team/scheduler')
  await expect(gitBar).toContainText('release/v1')
  await expect(gitBar).toContainText('deadbee')
  await expect(gitBar.getByRole('button', { name: 'Copy git ref' })).toBeVisible()
  await expect(gitBar.locator('a[href*="github.com"]')).toHaveCount(0)
  await expectAccessible(page, '.git-header-bar')

  // Reopen src/lease.py: exact copyable git ref shown, ZERO GitHub links!
  await page.getByRole('button', { name: /src\/lease\.py/ }).click()
  const genericArtifactDialog = page.getByRole('dialog', { name: 'src/lease.py' })
  await expect(genericArtifactDialog).toBeVisible()
  await expect(genericArtifactDialog.locator('.artifact-git-header')).toContainText(
    'src/lease.py@deadbee',
  )
  await expect(
    genericArtifactDialog.locator('.artifact-git-header').getByRole('button', {
      name: 'Copy git ref',
    }),
  ).toBeVisible()
  await expect(genericArtifactDialog.locator('a[href*="github.com"]')).toHaveCount(0)
  const genericCommentCard = genericArtifactDialog.locator('.artifact-comment-card', {
    hasText: 'Check lines 1–2 on GitHub binding.',
  })
  await expect(genericCommentCard).toContainText('src/lease.py@deadbee#L1-L2')
  await expect(genericCommentCard.getByRole('link', { name: /GitHub/ })).toHaveCount(0)
  await expectAccessible(page, 'dialog[open]')

  expect(errors).toEqual([])
})

test('dirty checkpoint discloses remote commit mismatch in TaskDrawer, rebound Repo A -> Repo B never mixes repo + commit, and 320px reflow has zero overflow', async ({
  page,
}) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))

  await enterDemo(page)
  const projResp = await page.request.get('/v1/projects')
  expect(projResp.ok()).toBeTruthy()
  const projectId = (await projResp.json())[0].id as string

  const wsResp = await page.request.post(`/v1/projects/${projectId}/workspaces`, {
    headers: { 'X-Markov-Client': 'web' },
    data: {
      title: 'Dirty & rebound provenance exploration',
      goal: 'Verify dirty TaskDrawer warning, Repo A -> Repo B coherence, and 320px reflow.',
    },
  })
  expect(wsResp.ok()).toBeTruthy()
  const createdWs = await wsResp.json()
  const wsId = createdWs.id as string

  // Bind Repo A with a 168-char branch name to also verify 320px reflow (S8)!
  const longBranch = `feat/${'scheduler-git-binding-reflow-check-'.repeat(4)}end`
  const bindAResp = await page.request.patch(`/v1/workspaces/${wsId}/git-binding`, {
    headers: { 'X-Markov-Client': 'web', 'If-Match': String(createdWs.version) },
    data: {
      repo_url: 'https://github.com/acme/repo-a',
      branch: longBranch,
      commit: '1111111222222233333333444444445555555566',
      subdir: 'packages/core',
    },
  })
  expect(bindAResp.ok()).toBeTruthy()

  // Publish c1 from Repo A with its own commit + subdir + git_dirty=true
  const cpCommitA = 'abcdef1234567890abcdef1234567890abcdef12'
  const draftResp = await page.request.post(`/v1/workspaces/${wsId}/checkpoint-drafts`, {
    headers: { 'X-Markov-Client': 'web' },
    data: {
      title: 'Dirty local snapshot on Repo A',
      summary: 'Contains local uncommitted edits.',
      repository: 'https://github.com/acme/repo-a',
      base_commit: cpCommitA,
      git_branch: longBranch,
      git_subdir: 'packages/core',
      git_dirty: true,
      files: [{ path: 'scheduler.py', content: 'line1 = 1\nline2 = 2\nline3 = 3\n', kind: 'code' }],
    },
  })
  expect(draftResp.ok()).toBeTruthy()
  const draft = (await draftResp.json()).draft
  const pubResp = await page.request.post(`/v1/checkpoint-drafts/${draft.id}/publish`, {
    headers: { 'X-Markov-Client': 'web' },
    data: { manifest_sha256: draft.manifest_sha256 },
  })
  expect(pubResp.ok()).toBeTruthy()

  // 1. Check 320px viewport reflow with 168-char branch (WCAG 1.4.10)
  await page.setViewportSize({ width: 320, height: 800 })
  await page.goto(`/explorations/${wsId}`)
  const gitBar = page.getByRole('region', { name: 'Git repository binding' })
  await expect(gitBar).toBeVisible()
  const hasOverflow = await page.evaluate(
    () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
  )
  expect(hasOverflow).toBe(false)
  await page.setViewportSize({ width: 1280, height: 900 })

  // 2. Open scheduler.py, comment on L2-L3, promote -> verify TaskDrawer dirty badge & Repo A link
  await page.getByRole('button', { name: /scheduler\.py/ }).click()
  const artifactDialog = page.getByRole('dialog', { name: 'scheduler.py' })
  await expect(artifactDialog).toBeVisible()
  await artifactDialog.getByRole('button', { name: 'Select line 2', exact: true }).click()
  await artifactDialog.getByRole('button', { name: 'Select line 3', exact: true }).click()
  await artifactDialog.getByLabel('Add a comment').fill('Audit lines 2–3 in scheduler.py.')
  await artifactDialog.getByRole('button', { name: 'Post comment' }).click()

  const card = artifactDialog.locator('.artifact-comment-card', {
    hasText: 'Audit lines 2–3 in scheduler.py.',
  })
  await expect(card).toBeVisible()
  await card.getByRole('button', { name: 'Turn into work request…' }).click()

  const reqDialog = page.getByRole('dialog')
  await reqDialog.getByRole('button', { name: 'Hand off work' }).click()

  const drawer = page.getByRole('dialog')
  // S4: Dirty disclosure visible inside TaskDrawer!
  await expect(drawer).toContainText('Snapshot files may differ from remote commit')
  const provenance = drawer.getByRole('region', { name: 'Promoted from artifact comment' })
  await expect(provenance).toBeVisible()
  await expect(provenance).toContainText('packages/core/scheduler.py@abcdef1#L2-L3')
  await expect(provenance.getByRole('link', { name: 'GitHub L2–L3' })).toHaveAttribute(
    'href',
    `https://github.com/acme/repo-a/blob/${cpCommitA}/packages/core/scheduler.py#L2-L3`,
  )
  await expectAccessible(page, 'dialog[open]')
  await drawer.getByRole('button', { name: 'Close dialog' }).click()

  // 3. B2: Rebind the exploration to Repo B -> c1 MUST still link to Repo A (NEVER repo-b/blob/cpCommitA!)
  const latestWs = (await (await page.request.get(`/v1/workspaces/${wsId}`)).json()).workspace
  const bindBResp = await page.request.patch(`/v1/workspaces/${wsId}/git-binding`, {
    headers: { 'X-Markov-Client': 'web', 'If-Match': String(latestWs.version) },
    data: {
      repo_url: 'https://github.com/acme/repo-b',
      branch: 'main',
      commit: '9999999888888877777777666666665555555544',
    },
  })
  expect(bindBResp.ok()).toBeTruthy()

  await page.goto(`/explorations/${wsId}`)
  await expect(gitBar).toContainText('acme/repo-b')
  await expect(gitBar).toContainText('Selected checkpoint from acme/repo-a')

  await page.locator('.source-file-button', { hasText: 'scheduler.py' }).click()
  const reboundDialog = page.getByRole('dialog', { name: 'scheduler.py' })
  await expect(reboundDialog).toBeVisible()
  await expect(
    reboundDialog.locator('.artifact-git-header').getByRole('link', { name: 'View on GitHub' }),
  ).toHaveAttribute(
    'href',
    `https://github.com/acme/repo-a/blob/${cpCommitA}/packages/core/scheduler.py`,
  )
  await expect(reboundDialog.locator('a[href*="acme/repo-b"]')).toHaveCount(0)

  expect(errors).toEqual([])
})
