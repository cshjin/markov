import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { ArrowRight, Blocks, ExternalLink, Pencil, Plus, ShieldCheck } from 'lucide-react'
import { api, post } from '../api'
import {
  Badge,
  Button,
  Dialog,
  Empty,
  ErrorState,
  Field,
  Form,
  IconButton,
  Loading,
} from '../components'
import { useApp } from '../context'
import { useAction } from '../hooks'
import type { Capability, CapabilityCatalog, CapabilityCategory } from '../types'

const CATEGORIES: [CapabilityCategory | 'all', string][] = [
  ['all', 'All capabilities'],
  ['analysis', 'Analysis'],
  ['compute', 'Compute'],
  ['visualization', 'Figures'],
  ['knowledge', 'Knowledge'],
  ['notebook', 'Notebooks'],
  ['application', 'Applications'],
]

const CATEGORY_LABEL = Object.fromEntries(CATEGORIES) as Record<CapabilityCategory, string>

const AVAILABILITY: Record<Capability['availability'], [string, string]> = {
  available: ['Available', 'sage'],
  configured: ['Configured', 'sage'],
  connection_required: ['Needs a runner', 'amber'],
  disabled: ['Disabled', 'neutral'],
}

// Built-in capabilities open the part of the workspace that does the work.
const DESTINATION: Record<Exclude<Capability['execution'], 'external_link'>, [string, string]> = {
  analysis_request: ['/team', 'Choose an agent'],
  research_panel: ['/studio', 'Open research studio'],
  campaign_request: ['/studio', 'Plan a campaign'],
  evidence_panel: ['/explorations', 'Browse explorations'],
}

/** Registered addresses are checked by the server; only a plain HTTPS address is offered here too. */
function launchAddress(capability: Capability): string | undefined {
  if (!capability.launch_url || !capability.enabled) return undefined
  try {
    const url = new URL(capability.launch_url)
    return url.protocol === 'https:' && !url.username && !url.password ? url.href : undefined
  } catch {
    return undefined
  }
}

export function CapabilitiesPage() {
  const { project, projectId, me, openNewProject } = useApp()
  const [category, setCategory] = useState<CapabilityCategory | 'all'>('all')
  const [editing, setEditing] = useState<Capability | 'new' | undefined>()
  const catalog = useQuery({
    queryKey: ['capabilities', projectId],
    queryFn: () => api<CapabilityCatalog>(`/projects/${projectId}/capabilities`),
    enabled: !!projectId,
  })
  if (!projectId)
    return (
      <Empty
        icon={Blocks}
        title="Capabilities belong to a project."
        action={
          <Button icon={Plus} onClick={openNewProject}>
            Create a project
          </Button>
        }
      >
        Then bring analysis, compute and your team's applications together.
      </Empty>
    )
  const isOwner = !!project?.members.some((m) => m.id === me.user.id && m.role === 'owner')
  const items =
    catalog.data?.capabilities.filter((c) => category === 'all' || c.category === category) ?? []
  return (
    <div className="page">
      <div className="page-heading">
        <div>
          <span className="eyebrow">ONE PLACE FOR WHAT YOUR TEAM CAN DO</span>
          <h1>Research capabilities.</h1>
          <p>
            Analysis, compute, figures, knowledge and your team's own applications. Listing a
            capability grants no execution authority.
          </p>
        </div>
        {isOwner && (
          <Button icon={Plus} onClick={() => setEditing('new')}>
            Register an application
          </Button>
        )}
      </div>
      <div className="filter-tabs standalone">
        {CATEGORIES.map(([value, label]) => (
          <button
            key={value}
            className={category === value ? 'active' : ''}
            onClick={() => setCategory(value)}
          >
            {label}
          </button>
        ))}
      </div>
      {catalog.isPending ? (
        <Loading />
      ) : catalog.error ? (
        <ErrorState error={catalog.error} retry={() => void catalog.refetch()} />
      ) : items.length ? (
        <div className="capability-grid">
          {items.map((capability) => (
            <CapabilityCard
              key={capability.id}
              capability={capability}
              onEdit={isOwner && !capability.builtin ? () => setEditing(capability) : undefined}
            />
          ))}
        </div>
      ) : (
        <Empty icon={Blocks} title="Nothing in this category yet.">
          {isOwner
            ? 'Register a notebook or application your team already uses.'
            : 'The project owner can register notebooks and applications.'}
        </Empty>
      )}
      {editing && (
        <CapabilityModal
          existing={editing === 'new' ? undefined : editing}
          onClose={() => setEditing(undefined)}
        />
      )}
    </div>
  )
}

function CapabilityCard({ capability, onEdit }: { capability: Capability; onEdit?: () => void }) {
  const [availability, tone] = AVAILABILITY[capability.availability]
  const address = launchAddress(capability)
  const endpoints = capability.configured_endpoints ?? 0
  return (
    <article className="panel capability-card">
      <div className="capability-card-header">
        <span className="capability-category">{CATEGORY_LABEL[capability.category]}</span>
        {onEdit && <IconButton icon={Pencil} label={`Edit ${capability.title}`} onClick={onEdit} />}
      </div>
      <h3>{capability.title}</h3>
      <small className="capability-provider">
        {capability.builtin ? 'Built in' : capability.provider}
        {!capability.builtin && ` · v${capability.version}`}
      </small>
      <p className="capability-description">{capability.description}</p>
      <div className="capability-badges">
        <Badge tone={tone}>{availability}</Badge>
        {capability.verification === 'experimental' && <Badge tone="amber">Experimental</Badge>}
        {endpoints > 0 && (
          <Badge tone="blue">
            {capability.online_endpoints ?? 0} of {endpoints} runner{endpoints === 1 ? '' : 's'}{' '}
            online
          </Badge>
        )}
      </div>
      {!capability.builtin && (
        <small className="capability-note">
          Registered by the project owner. It opens under the application's own sign-in; access is
          not verified here.
        </small>
      )}
      <div className="capability-actions">
        {capability.execution === 'external_link' ? (
          address ? (
            <a className="button button-secondary" href={address} target="_blank" rel="noreferrer">
              <ExternalLink size={16} />
              Open application
            </a>
          ) : null
        ) : (
          <>
            <Link className="button button-secondary" to={DESTINATION[capability.execution][0]}>
              {DESTINATION[capability.execution][1]}
              <ArrowRight size={16} />
            </Link>
            {capability.availability === 'connection_required' &&
              DESTINATION[capability.execution][0] !== '/team' && (
                <Link className="text-link" to="/team">
                  Connect a runner
                </Link>
              )}
          </>
        )}
      </div>
    </article>
  )
}

function CapabilityModal({ existing, onClose }: { existing?: Capability; onClose: () => void }) {
  const { projectId } = useApp()
  const [key, setKey] = useState(existing?.key ?? '')
  const [title, setTitle] = useState(existing?.title ?? '')
  const [category, setCategory] = useState<CapabilityCategory>(existing?.category ?? 'application')
  const [provider, setProvider] = useState(existing?.provider ?? '')
  const [description, setDescription] = useState(existing?.description ?? '')
  const [url, setUrl] = useState(existing?.launch_url ?? 'https://')
  const [enabled, setEnabled] = useState(existing?.enabled ?? true)
  const action = useAction(
    () =>
      post(`/projects/${projectId}/capabilities`, {
        key,
        title,
        category,
        provider,
        description,
        launch_url: url,
        enabled,
        previous_id: existing?.id ?? null,
      }),
    onClose,
    existing ? 'A new version of this capability is published.' : 'Capability registered.',
  )
  return (
    <Dialog
      title={existing ? `Update ${existing.title}` : 'Register an application'}
      description="Every change publishes a new version; earlier versions stay readable."
      onClose={onClose}
    >
      <Form
        onSubmit={(e) => {
          e.preventDefault()
          action.mutate()
        }}
      >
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
          <Field label="Capability key" hint="Lowercase; stays the same across versions.">
            <input
              required
              disabled={!!existing}
              pattern="[a-z][a-z0-9_-]{1,79}"
              value={key}
              onChange={(e) => setKey(e.target.value.toLowerCase())}
            />
          </Field>
        </div>
        <div className="form-row">
          <Field label="Category">
            <select
              value={category}
              onChange={(e) => setCategory(e.target.value as CapabilityCategory)}
            >
              <option value="application">Application</option>
              <option value="notebook">Notebook</option>
              <option value="knowledge">Knowledge</option>
              <option value="analysis">Analysis</option>
              <option value="compute">Compute</option>
              <option value="visualization">Figures</option>
            </select>
          </Field>
          <Field label="Provider">
            <input
              required
              maxLength={100}
              value={provider}
              onChange={(e) => setProvider(e.target.value)}
            />
          </Field>
        </div>
        <Field
          label="Application address"
          hint="A stable HTTPS address, without credentials, query secrets or fragments."
        >
          <input
            required
            type="url"
            pattern="https://.*"
            maxLength={2000}
            value={url}
            onChange={(e) => setUrl(e.target.value)}
          />
        </Field>
        <Field label="Description and access requirements">
          <textarea
            required
            rows={3}
            maxLength={4000}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
          />
        </Field>
        {existing && (
          <label className="checkbox-line">
            <input
              type="checkbox"
              checked={enabled}
              onChange={(e) => setEnabled(e.target.checked)}
            />
            Offer this capability to the project
          </label>
        )}
        <div className="info-callout">
          <ShieldCheck size={20} />
          <p>
            Members open it under the application's own sign-in. No command, credential or plugin
            code is stored, and listing it grants no execution authority.
          </p>
        </div>
        <div className="dialog-actions">
          <Button variant="secondary" type="button" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={action.isPending}>
            {existing ? 'Publish new version' : 'Register'}
          </Button>
        </div>
      </Form>
    </Dialog>
  )
}
