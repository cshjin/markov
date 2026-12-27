import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { BookOpen, History, Plus, ShieldAlert, Upload } from 'lucide-react'
import { api, fullDate, personName, post, put } from '../api'
import { Badge, Button, Dialog, Empty, ErrorState, Field, Form, Loading } from '../components'
import { useApp } from '../context'
import { useAction } from '../hooks'
import { SKILL_HANDLE_PATTERN } from '../patterns'
import type { Agent, FrozenSkill, Skill, SkillBinding, SkillProvenance, Task } from '../types'

const HANDLE = SKILL_HANDLE_PATTERN

function provenanceLabel(provenance: SkillProvenance): string {
  switch (provenance.kind) {
    case 'imported':
      return `Imported from ${provenance.source_url}${provenance.commit ? ` at ${provenance.commit.slice(0, 12)}` : ''}`
    case 'checkpoint':
      return `Published from ${provenance.path} in a shared checkpoint`
    case 'review':
      return `Saved from a review (${provenance.review_status.replaceAll('_', ' ')})`
    default:
      return 'Written in Markov'
  }
}

function useProjectSkills(projectId?: string) {
  return useQuery({
    queryKey: ['skills', projectId],
    queryFn: () => api<Skill[]>(`/projects/${projectId}/skills`),
    enabled: !!projectId,
  })
}

export function SkillsPage() {
  const { project, projectId, openNewProject } = useApp()
  const skills = useProjectSkills(projectId)
  const [creating, setCreating] = useState(false)
  const [open, setOpen] = useState<string>()
  if (!projectId)
    return (
      <Empty
        icon={BookOpen}
        title="Skills belong to a project."
        action={
          <Button icon={Plus} onClick={openNewProject}>
            Create a project
          </Button>
        }
      >
        Then write down the methods your agents should follow.
      </Empty>
    )
  return (
    <div className="page">
      <div className="page-heading">
        <div>
          <h1>Skills</h1>
          <p>
            Methods your team's agents receive as text with each task, such as a units convention or
            an analysis checklist. Every change is a new version, and each task keeps the versions
            it was given.
          </p>
        </div>
        <Button icon={Plus} onClick={() => setCreating(true)}>
          New skill
        </Button>
      </div>
      {skills.isPending ? (
        <Loading />
      ) : skills.error ? (
        <ErrorState error={skills.error} retry={() => void skills.refetch()} />
      ) : skills.data?.length ? (
        <div className="capability-grid">
          {skills.data.map((skill) => (
            <article className="panel capability-card skill-card" key={skill.id}>
              <div className="capability-card-header">
                <span className="capability-category">{skill.handle}</span>
                {skill.latest?.trust === 'untrusted_text' && <Badge tone="amber">Imported</Badge>}
              </div>
              <h3>{skill.title}</h3>
              <small className="capability-provider">
                v{skill.latest?.sequence ?? 0} ·{' '}
                {personName(skill.owner_id, project?.members ?? [])}
              </small>
              {skill.description && <p className="capability-description">{skill.description}</p>}
              <div className="capability-actions">
                <Button variant="secondary" icon={History} onClick={() => setOpen(skill.id)}>
                  Open {skill.handle}
                </Button>
              </div>
            </article>
          ))}
        </div>
      ) : (
        <Empty icon={BookOpen} title="No skills yet.">
          Write the first method your agents should follow, or save one from a review.
        </Empty>
      )}
      {creating && <SkillEditor onClose={() => setCreating(false)} />}
      {open && <SkillDetail skillId={open} onClose={() => setOpen(undefined)} />}
    </div>
  )
}

function SkillDetail({ skillId, onClose }: { skillId: string; onClose: () => void }) {
  const { project, me } = useApp()
  const [version, setVersion] = useState<string>()
  const [publishing, setPublishing] = useState(false)
  const skill = useQuery({
    queryKey: ['skill', skillId],
    queryFn: () => api<Skill>(`/skills/${skillId}`),
  })
  const shown = useQuery({
    queryKey: ['skill-version', version],
    queryFn: () => api<NonNullable<Skill['latest']>>(`/skill-versions/${version}`),
    enabled: !!version,
  })
  const data = skill.data
  const current = version ? shown.data : data?.latest
  const canPublish =
    !!data &&
    (data.owner_id === me.user.id ||
      !!project?.members.some((m) => m.id === me.user.id && m.role === 'owner'))
  return (
    <Dialog title={data ? `${data.title} (${data.handle})` : 'Skill'} onClose={onClose} drawer wide>
      {skill.isPending ? (
        <Loading />
      ) : skill.error || !data ? (
        <ErrorState error={skill.error} />
      ) : (
        <div className="skill-detail">
          {data.description && <p>{data.description}</p>}
          <ul className="skill-versions" aria-label="Versions">
            {data.versions?.map((v) => {
              const selected = (version ?? data.latest?.id) === v.id
              return (
                <li key={v.id}>
                  <button
                    className={selected ? 'active' : ''}
                    aria-pressed={selected}
                    onClick={() => setVersion(v.id === data.latest?.id ? undefined : v.id)}
                  >
                    v{v.sequence}
                    <small>
                      {personName(v.author_id, project?.members ?? [])} · {fullDate(v.created_at)}
                    </small>
                  </button>
                </li>
              )
            })}
          </ul>
          {version && shown.isPending && <Loading />}
          {version && shown.error && <ErrorState error={shown.error} />}
          {current && (
            <section aria-label={`Version ${current.sequence}`}>
              <p className="skill-provenance">
                {current.trust === 'untrusted_text' && <ShieldAlert size={15} />}
                {provenanceLabel(current.provenance)} · sha256 {current.sha256.slice(0, 12)}
              </p>
              {current.trust === 'untrusted_text' && (
                <p className="info-callout">
                  Somebody else's text, shown as written. Markov never runs it; agents receive it as
                  guidance only.
                </p>
              )}
              <pre
                className="skill-text"
                role="region"
                aria-label={`Text of version ${current.sequence}`}
                tabIndex={0}
              >
                {current.content}
              </pre>
              {current.files.map((file) => (
                <details key={file.path}>
                  <summary>{file.path}</summary>
                  <pre className="skill-text" role="region" aria-label={file.path} tabIndex={0}>
                    {file.content}
                  </pre>
                </details>
              ))}
            </section>
          )}
          {canPublish && data.latest && (
            <Button icon={Upload} onClick={() => setPublishing(true)}>
              Publish a new version
            </Button>
          )}
          {publishing && data.latest && (
            <SkillEditor existing={data} onClose={() => setPublishing(false)} />
          )}
        </div>
      )}
    </Dialog>
  )
}

/** A new skill, or a new version of `existing`. Saving from a review records the review. */
export function SkillEditor({
  existing,
  fromReview,
  initial,
  restricted,
  onClose,
}: {
  existing?: Skill
  fromReview?: Task
  initial?: string
  /** The source exploration has a narrower audience than the project. */
  restricted?: boolean
  onClose: () => void
}) {
  const { projectId } = useApp()
  const [handle, setHandle] = useState('')
  const [title, setTitle] = useState('')
  const [description, setDescription] = useState('')
  const [content, setContent] = useState(initial ?? existing?.latest?.content ?? '')
  const provenance = fromReview ? { kind: 'review', task_id: fromReview.id } : { kind: 'authored' }
  const action = useAction(
    () =>
      existing
        ? post(`/skills/${existing.id}/versions`, {
            supersedes_id: existing.latest?.id,
            content,
            files: (existing.latest?.files ?? []).map((f) => ({
              path: f.path,
              content: f.content ?? '',
            })),
            provenance,
          })
        : post(`/projects/${projectId}/skills`, {
            handle,
            title,
            description,
            content,
            provenance,
          }),
    onClose,
    existing ? `Published a new version of ${existing.handle}.` : 'Skill published.',
  )
  return (
    <Dialog
      title={existing ? `New version of ${existing.handle}` : 'New skill'}
      description="Earlier versions never change; tasks keep the versions they were given."
      onClose={onClose}
    >
      <Form
        onSubmit={(e) => {
          e.preventDefault()
          action.mutate()
        }}
      >
        {!existing && (
          <>
            <div className="form-row">
              <Field label="Name">
                <input
                  autoFocus
                  required
                  maxLength={180}
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                />
              </Field>
              <Field label="Skill handle" hint="Lowercase letters, digits and dashes.">
                <input
                  required
                  pattern={HANDLE}
                  value={handle}
                  onChange={(e) => setHandle(e.target.value.toLowerCase())}
                />
              </Field>
            </div>
            <Field label="What it is for (optional)">
              <input
                maxLength={2000}
                value={description}
                onChange={(e) => setDescription(e.target.value)}
              />
            </Field>
          </>
        )}
        <Field
          label="SKILL.md"
          hint={
            fromReview
              ? 'Saved under your name, with a link to the review it came from.'
              : 'Plain text the agents receive with each task.'
          }
        >
          <textarea
            required
            rows={12}
            maxLength={65536}
            value={content}
            onChange={(e) => setContent(e.target.value)}
          />
        </Field>
        {restricted && (
          <p className="warning-callout">
            This exploration is open to selected people only. The skill text will be readable by
            everyone in the project.
          </p>
        )}
        <div className="dialog-actions">
          <Button type="button" variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={action.isPending}>
            {existing ? 'Publish version' : 'Publish skill'}
          </Button>
        </div>
      </Form>
    </Dialog>
  )
}

/** The agent owner's bindings: pinned to a version, or the latest one when a task is created. */
export function AgentSkillsDialog({ agent, onClose }: { agent: Agent; onClose: () => void }) {
  const { projectId } = useApp()
  const skills = useProjectSkills(projectId)
  const [bindings, setBindings] = useState<SkillBinding[]>(agent.skills ?? [])
  // Versions pinned when the dialog opened stay selectable after switching away from them.
  const pinned = new Map(
    (agent.skills ?? []).filter((b) => b.version_id).map((b) => [b.skill_id, b] as const),
  )
  const action = useAction(
    () =>
      put(`/agents/${agent.id}/skills`, {
        bindings: bindings.map((b) => ({
          skill_id: b.skill_id,
          version_id: b.version_id,
          required: b.required,
        })),
      }),
    onClose,
    `Updated the skills bound to @${agent.handle}.`,
  )
  const toggle = (skill: Skill, bound: boolean) =>
    setBindings((current) =>
      bound
        ? [
            ...current,
            {
              skill_id: skill.id,
              handle: skill.handle,
              title: skill.title,
              version_id: null,
              sequence: null,
              tracks_latest: true,
              required: false,
            },
          ]
        : current.filter((b) => b.skill_id !== skill.id),
    )
  const update = (skillId: string, change: Partial<SkillBinding>) =>
    setBindings((current) => current.map((b) => (b.skill_id === skillId ? { ...b, ...change } : b)))
  return (
    <Dialog
      title={`Skills for @${agent.handle}`}
      description="Each task freezes the exact versions it is given, so changing these never changes earlier work."
      onClose={onClose}
    >
      {skills.isPending ? (
        <Loading />
      ) : skills.error ? (
        <ErrorState error={skills.error} />
      ) : !skills.data?.length ? (
        <Empty icon={BookOpen} title="This project has no skills yet." />
      ) : (
        <Form
          onSubmit={(e) => {
            e.preventDefault()
            action.mutate()
          }}
        >
          <div className="skill-bindings">
            {skills.data.map((skill) => {
              const binding = bindings.find((b) => b.skill_id === skill.id)
              return (
                <fieldset key={skill.id} className="skill-binding">
                  <legend className="visually-hidden">{skill.title}</legend>
                  <label className="checkbox-line">
                    <input
                      type="checkbox"
                      checked={!!binding}
                      onChange={(e) => toggle(skill, e.target.checked)}
                    />
                    {skill.title} <small>({skill.handle})</small>
                  </label>
                  {binding && (
                    <div className="form-row">
                      <Field label={`Version of ${skill.handle}`}>
                        <select
                          value={binding.version_id ?? ''}
                          onChange={(e) =>
                            update(skill.id, {
                              version_id: e.target.value || null,
                              tracks_latest: !e.target.value,
                            })
                          }
                        >
                          <option value="">Latest when a task is created</option>
                          {skill.latest && (
                            <option value={skill.latest.id}>Pin v{skill.latest.sequence}</option>
                          )}
                          {(() => {
                            const before = pinned.get(skill.id)
                            return (
                              before?.version_id &&
                              before.version_id !== skill.latest?.id && (
                                <option value={before.version_id}>Pinned v{before.sequence}</option>
                              )
                            )
                          })()}
                        </select>
                      </Field>
                      <label className="checkbox-line">
                        <input
                          type="checkbox"
                          checked={binding.required}
                          onChange={(e) => update(skill.id, { required: e.target.checked })}
                        />
                        Required: fail the task if {skill.handle} does not fit
                      </label>
                    </div>
                  )}
                </fieldset>
              )
            })}
          </div>
          <div className="dialog-actions">
            <Button type="button" variant="ghost" onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" loading={action.isPending}>
              Save skills
            </Button>
          </div>
        </Form>
      )}
    </Dialog>
  )
}

export function SkillChips({ skills }: { skills?: SkillBinding[] }) {
  if (!skills?.length) return null
  return (
    <div className="agent-capabilities agent-skills" role="group" aria-label="Skills">
      {skills.map((skill) => (
        <span key={skill.skill_id} title={skill.title}>
          {skill.handle} {skill.tracks_latest ? '· latest' : `· v${skill.sequence}`}
          {skill.required ? ' · required' : ''}
        </span>
      ))}
    </div>
  )
}

/** What a skill version's delivery record says for this task. */
function delivery(task: Task, skill: FrozenSkill): string {
  const details = task.evidence?.[0]?.details
  const listed = (value: unknown) =>
    (Array.isArray(value) ? value : []).filter(
      (item): item is Record<string, unknown> => !!item && typeof item === 'object',
    )
  const omitted = listed(details?.omitted)
  const included = listed(details?.skills_included)
  if (task.manifest?.operation.kind === 'recipe') return 'not used by a recipe run'
  if (omitted.some((item) => item.path === `skill:${skill.handle}@v${skill.sequence}`))
    return 'omitted: it did not fit the context budget'
  if (included.some((item) => item.sha256 === skill.sha256)) return "in the model's context"
  if (['succeeded', 'failed', 'cancelled'].includes(task.status))
    return 'delivery not confirmed by the runner'
  return 'not delivered yet'
}

/** Skills frozen into a task, and what its evidence says reached the model. */
export function SkillReceipt({ task }: { task: Task }) {
  const skills = task.manifest?.skills
  if (!skills?.length) return null
  return (
    <section className="skill-receipt" aria-labelledby={`skills-${task.id}`}>
      <h3 id={`skills-${task.id}`}>Skills frozen into this task</h3>
      <ul>
        {skills.map((skill) => (
          <li key={skill.version_id}>
            <b>{skill.handle}</b> v{skill.sequence}
            <small>
              {' '}
              · {skill.binding === 'agent' ? "agent's skill" : 'added to this request'}
              {skill.pinned ? ' · pinned' : ''}
              {skill.required ? ' · required' : ''} · {delivery(task, skill)} · sha256{' '}
              {skill.sha256.slice(0, 12)}
            </small>
          </li>
        ))}
      </ul>
      <small>Even text that reached the model is not evidence that the agent followed it.</small>
    </section>
  )
}

/** Save a review as a new skill, or as a new version of a skill you may publish to. */
export function SaveReviewAsSkill({
  task,
  restricted,
  onClose,
}: {
  task: Task
  restricted: boolean
  onClose: () => void
}) {
  const { project, projectId, me } = useApp()
  const skills = useProjectSkills(projectId)
  const [target, setTarget] = useState<string>()
  const [chosen, setChosen] = useState(false)
  const projectOwner = !!project?.members.some((m) => m.id === me.user.id && m.role === 'owner')
  const mine = (skills.data ?? []).filter((skill) => skill.owner_id === me.user.id || projectOwner)
  const note = task.latest_review?.note ?? ''
  if (chosen) {
    const existing = mine.find((skill) => skill.id === target)
    return (
      <SkillEditorForExisting
        skillId={existing?.id}
        task={task}
        note={note}
        restricted={restricted}
        onClose={onClose}
      />
    )
  }
  return (
    <Dialog
      title="Save this review as a skill"
      description="The text is saved under your name with a link to this review."
      onClose={onClose}
    >
      <Form
        onSubmit={(event) => {
          event.preventDefault()
          setChosen(true)
        }}
      >
        <Field label="Save as">
          <select value={target ?? ''} onChange={(e) => setTarget(e.target.value || undefined)}>
            <option value="">A new skill</option>
            {mine.map((skill) => (
              <option key={skill.id} value={skill.id}>
                A new version of {skill.title} ({skill.handle})
              </option>
            ))}
          </select>
        </Field>
        <div className="dialog-actions">
          <Button type="button" variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit">Continue</Button>
        </div>
      </Form>
    </Dialog>
  )
}

function SkillEditorForExisting({
  skillId,
  task,
  note,
  restricted,
  onClose,
}: {
  skillId?: string
  task: Task
  note: string
  restricted: boolean
  onClose: () => void
}) {
  const skill = useQuery({
    queryKey: ['skill', skillId],
    queryFn: () => api<Skill>(`/skills/${skillId}`),
    enabled: !!skillId,
  })
  if (skillId && (skill.isPending || skill.error))
    return (
      <Dialog title="Save as a skill version" onClose={onClose}>
        {skill.isPending ? <Loading /> : <ErrorState error={skill.error} />}
      </Dialog>
    )
  const existing = skill.data
  const initial = existing?.latest?.content
    ? `${existing.latest.content.trimEnd()}\n\n${note}`.trim()
    : note
  return (
    <SkillEditor
      existing={existing}
      fromReview={task}
      initial={initial}
      restricted={restricted}
      onClose={onClose}
    />
  )
}
