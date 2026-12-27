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

test('bind GitHub repo with branch and commit, verify header/artifact/comment line links, switch to generic Git remote without broken GitHub URLs, and pass Axe WCAG 2.1 AA', async ({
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

  // 4. Click line 1 and line 2 in the line-numbered artifact viewer -> pre-fills inputs & updates link!
  await artifactDialog.getByRole('button', { name: 'Select line 1', exact: true }).click()
  await artifactDialog.getByRole('button', { name: 'Select line 2', exact: true }).click()
  await expect(artifactDialog.getByLabel('Start line (optional)')).toHaveValue('1')
  await expect(artifactDialog.getByLabel('End line (optional)')).toHaveValue('2')
  await expect(fileGitBar).toContainText('src/lease.py@a1b2c3d#L1-L2')
  await expect(fileGitBar.getByRole('link', { name: /View on GitHub \(L1–L2\)/ })).toHaveAttribute(
    'href',
    `https://github.com/cshjin/markov/blob/${commitSha}/src/lease.py#L1-L2`,
  )

  // 5. Post a line-anchored comment and verify its "GitHub L1–L2" deep link + Axe AA
  await artifactDialog.getByLabel('Add a comment').fill('Check lines 1–2 on GitHub binding.')
  await artifactDialog.getByRole('button', { name: 'Post comment' }).click()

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

  // 6. Switch to a generic SSH Git remote and verify copyable Git ref without broken GitHub URLs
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

test('dirty checkpoint discloses remote commit mismatch and TaskDrawer shows Git ref and GitHub line link for promoted comment', async ({
  page,
}) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))

  await enterDemo(page)
  const projResp = await page.request.get('/v1/projects')
  expect(projResp.ok()).toBeTruthy()
  const projectId = (await projResp.json())[0].id as string

  // Create a dedicated exploration bound to GitHub and publish a dirty checkpoint with base_commit.
  const wsResp = await page.request.post(`/v1/projects/${projectId}/workspaces`, {
    headers: { 'X-Markov-Client': 'web' },
    data: {
      title: 'Dirty Git checkout exploration',
      goal: 'Verify dirty badge and TaskDrawer links.',
    },
  })
  expect(wsResp.ok()).toBeTruthy()
  const wsId = (await wsResp.json()).id as string

  const bindResp = await page.request.patch(`/v1/workspaces/${wsId}/git-binding`, {
    headers: { 'X-Markov-Client': 'web' },
    data: {
      repo_url: 'https://github.com/cshjin/markov',
      branch: 'feat/git-links',
      commit: '1111111222222233333333444444445555555566',
      subdir: 'packages/core',
    },
  })
  expect(bindResp.ok()).toBeTruthy()

  const cpCommit = 'abcdef1234567890abcdef1234567890abcdef12'
  const draftResp = await page.request.post(`/v1/workspaces/${wsId}/checkpoint-drafts`, {
    headers: { 'X-Markov-Client': 'web' },
    data: {
      title: 'Dirty local snapshot',
      summary: 'Contains local uncommitted edits.',
      repository: 'https://github.com/cshjin/markov',
      base_commit: cpCommit,
      git_branch: 'feat/git-links',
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

  await page.goto(`/explorations/${wsId}`)
  const gitBar = page.getByRole('region', { name: 'Git repository binding' })
  await expect(gitBar).toBeVisible()
  // Prefers checkpoint's own base_commit (abcdef1) over exploration binding commit (1111111)
  await expect(gitBar.getByRole('link', { name: 'abcdef1' })).toHaveAttribute(
    'href',
    `https://github.com/cshjin/markov/commit/${cpCommit}`,
  )
  await expect(gitBar).toContainText('Snapshot files may differ from remote commit')
  await expectAccessible(page, '.git-header-bar')

  // Open scheduler.py, post a comment on L2–L3, promote to work request, and verify TaskDrawer Git link!
  await page.getByRole('button', { name: /scheduler\.py/ }).click()
  const artifactDialog = page.getByRole('dialog', { name: 'scheduler.py' })
  await expect(artifactDialog).toBeVisible()
  await expect(artifactDialog.locator('.artifact-git-header')).toContainText(
    'packages/core/scheduler.py@abcdef1',
  )
  await expect(artifactDialog.locator('.artifact-git-header')).toContainText(
    'Snapshot files may differ from remote commit',
  )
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
  const provenance = drawer.getByRole('region', { name: 'Promoted from artifact comment' })
  await expect(provenance).toBeVisible()
  await expect(provenance).toContainText('packages/core/scheduler.py@abcdef1#L2-L3')
  await expect(provenance.getByRole('link', { name: 'GitHub L2–L3' })).toHaveAttribute(
    'href',
    `https://github.com/cshjin/markov/blob/${cpCommit}/packages/core/scheduler.py#L2-L3`,
  )
  await expectAccessible(page, 'dialog[open]')

  expect(errors).toEqual([])
})
