import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { ArrowRight, BookOpen, Bot, Link2, ShieldCheck, Users, X } from 'lucide-react'
import {
  agentModelLabel,
  agentReadiness,
  executionModeLabel,
  formatBoundaryPills,
  hasActiveSessionBridge,
  resolveAgentRequestRoute,
  shortPolicyLabel,
} from './agents'
import { Avatar, Badge, Button } from './components'
import type { Agent, Checkpoint, ProjectState, WorkspaceState } from './types'

interface OpenCardState {
  id: string
  pinned: boolean
}

export function WorkspaceOrg({
  state,
  project,
  currentUserId,
  checkpoint,
  focusAgentSignal,
  onAskAgent,
}: {
  state: WorkspaceState
  project?: ProjectState
  currentUserId: string
  checkpoint?: Checkpoint
  focusAgentSignal?: { id: string; seq: number } | null
  onAskAgent: (agentId: string, kind: 'analysis' | 'experiment') => void
}) {
  const baseId = useId()
  const rootRef = useRef<HTMLElement>(null)
  const triggerRefs = useRef<Record<string, HTMLButtonElement | null>>({})
  const wrapRefs = useRef<Record<string, HTMLDivElement | null>>({})
  const closeTimer = useRef<number | null>(null)
  const suppressFocusOpenIdRef = useRef<string | null>(null)
  const [openState, setOpenState] = useState<OpenCardState | null>(null)
  const [alignRightId, setAlignRightId] = useState<string | null>(null)

  const cancelClose = useCallback(() => {
    if (closeTimer.current !== null) {
      window.clearTimeout(closeTimer.current)
      closeTimer.current = null
    }
  }, [])

  const scheduleClose = useCallback(
    (id: string) => {
      cancelClose()
      closeTimer.current = window.setTimeout(() => {
        closeTimer.current = null
        const wrap = wrapRefs.current[id]
        // Never close and drop keyboard focus to document.body while focus is inside the chip or card.
        if (wrap && document.activeElement && wrap.contains(document.activeElement)) {
          return
        }
        setOpenState((current) =>
          current && current.id === id && !current.pinned ? null : current,
        )
      }, 180)
    },
    [cancelClose],
  )

  const updateAlignment = useCallback((id: string) => {
    const wrap = wrapRefs.current[id]
    if (!wrap) return
    const rect = wrap.getBoundingClientRect()
    const cardWidth = Math.min(360, window.innerWidth - 32)
    const overflowsRight = rect.left + cardWidth > window.innerWidth - 16
    const fitsLeft = rect.right - cardWidth >= 16
    setAlignRightId(overflowsRight && fitsLeft ? id : null)
  }, [])

  const closeCardAndRestoreFocus = useCallback(
    (id: string) => {
      cancelClose()
      suppressFocusOpenIdRef.current = id
      setOpenState(null)
      triggerRefs.current[id]?.focus()
    },
    [cancelClose],
  )

  useEffect(() => {
    return () => cancelClose()
  }, [cancelClose])

  // Restore focus to originating chip when NewRequestModal closes without reopening the popover.
  useEffect(() => {
    if (!focusAgentSignal) return
    const { id } = focusAgentSignal
    suppressFocusOpenIdRef.current = id
    triggerRefs.current[id]?.focus()
  }, [focusAgentSignal])

  useEffect(() => {
    if (!openState) return
    const activeId = openState.id
    const onResize = () => updateAlignment(activeId)
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      event.preventDefault()
      const activeEl = document.activeElement
      const wrap = wrapRefs.current[activeId]
      cancelClose()
      if (wrap && activeEl && wrap.contains(activeEl)) {
        suppressFocusOpenIdRef.current = activeId
        setOpenState(null)
        triggerRefs.current[activeId]?.focus()
      } else {
        setOpenState(null)
      }
    }
    const onPointerDown = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) {
        cancelClose()
        setOpenState(null)
      }
    }
    window.addEventListener('resize', onResize)
    document.addEventListener('keydown', onKeyDown)
    document.addEventListener('pointerdown', onPointerDown)
    return () => {
      window.removeEventListener('resize', onResize)
      document.removeEventListener('keydown', onKeyDown)
      document.removeEventListener('pointerdown', onPointerDown)
    }
  }, [openState, cancelClose, updateAlignment])

  // Strict exploration-audience filter: only people and agents returned in `state.principals`.
  const humans = state.principals.filter((principal) => principal.kind === 'human')
  const orderedHumans = [
    ...humans.filter((person) => person.id === currentUserId),
    ...humans.filter((person) => person.id !== currentUserId),
  ]
  const authorizedAgents = state.principals.filter((principal) => principal.kind === 'agent')
  const matchingProject = project?.project.id === state.workspace.project_id ? project : undefined
  const agentsLoading = !matchingProject
  const projectAgentsById = new Map<string, Agent>(
    (matchingProject?.agents ?? []).map((agent) => [agent.id, agent]),
  )

  if (!orderedHumans.length) return null

  const isArchived = state.workspace.status === 'archived'
  const hasCheckpoint = Boolean(checkpoint)

  const handleHoverEnter = (id: string) => {
    cancelClose()
    setOpenState((current) => {
      // Do not silently override a click-pinned card when hovering a sibling chip.
      if (current?.pinned && current.id !== id) return current
      if (current?.id === id) return current
      updateAlignment(id)
      return { id, pinned: false }
    })
  }

  const handleFocus = (id: string) => {
    if (suppressFocusOpenIdRef.current === id) {
      suppressFocusOpenIdRef.current = null
      return
    }
    cancelClose()
    updateAlignment(id)
    setOpenState((current) => (current?.id === id ? current : { id, pinned: false }))
  }

  const handleChipClick = (id: string) => {
    cancelClose()
    suppressFocusOpenIdRef.current = null
    if (openState?.id === id && openState.pinned) {
      setOpenState(null)
      return
    }
    updateAlignment(id)
    setOpenState({ id, pinned: true })
  }

  return (
    <section
      ref={rootRef}
      className="workspace-org"
      aria-label="Team and agents in this exploration"
    >
      <div className="workspace-org-header">
        <span className="workspace-org-title">
          <Users size={15} aria-hidden="true" />
          Team &amp; agents
        </span>
        <span className="workspace-org-count">
          {orderedHumans.length} {orderedHumans.length === 1 ? 'person' : 'people'} ·{' '}
          {authorizedAgents.length} {authorizedAgents.length === 1 ? 'agent' : 'agents'}
        </span>
      </div>
      <div className="workspace-org-groups">
        {orderedHumans.map((person) => {
          const isYou = person.id === currentUserId
          const ownedAgents = authorizedAgents.filter((agent) => agent.owner_id === person.id)
          return (
            <div
              key={person.id}
              className={`org-person-group ${isYou ? 'org-person-self' : ''}`}
              aria-label={isYou ? `You (${person.name})` : person.name}
            >
              <div className="org-person-identity">
                <Avatar name={person.name} size="small" />
                <span className="org-person-name">{person.name}</span>
                {isYou && <span className="org-you-pill">You</span>}
                <span className="org-person-handle">@{person.handle}</span>
              </div>
              {ownedAgents.length > 0 ? (
                <div className="org-person-agents">
                  {ownedAgents.map((principal) => {
                    const candidate = projectAgentsById.get(principal.id)
                    const agent = candidate?.owner_id === person.id ? candidate : undefined
                    const readiness = agentReadiness(
                      principal,
                      agent,
                      state.tasks,
                      currentUserId,
                      agentsLoading,
                    )
                    // Task counters strictly scoped to this exploration's tasks (`state.tasks`).
                    const explorationTasks = state.tasks.filter(
                      (task) => task.agent_id === principal.id,
                    )
                    const succeededCount = explorationTasks.filter(
                      (task) => task.status === 'succeeded',
                    ).length
                    const acceptedCount = explorationTasks.filter(
                      (task) => task.review_status === 'accepted',
                    ).length
                    const route = resolveAgentRequestRoute(principal, agent, {
                      agentsLoading,
                      hasCheckpoint,
                      isArchived,
                    })
                    const isOpen = openState?.id === principal.id
                    const cardId = `${baseId}-card-${principal.id}`
                    const summaryId = `${baseId}-summary-${principal.id}`
                    const name = agent?.name ?? principal.name
                    const tagline = (agent?.tagline ?? principal.tagline ?? '').trim()
                    const description = (agent?.description ?? '').trim()
                    const capabilities = agent?.capabilities ?? principal.capabilities ?? []
                    const skills = agent?.skills ?? []
                    const activeBridges = (agent?.session_bridges ?? []).filter(
                      (bridge) => bridge.status === 'active',
                    )
                    const hasBridge = hasActiveSessionBridge(agent)
                    const effectiveBoundaries = agent?.boundaries ?? principal.boundaries
                    const boundaryItems = formatBoundaryPills(effectiveBoundaries, {
                      executionMode: agent?.execution_mode,
                      hasOpenCodeBridge: activeBridges.some(
                        (bridge) => bridge.runtime_kind === 'opencode',
                      ),
                    })
                    const scopeNote = effectiveBoundaries?.scope_note ?? null

                    return (
                      <div
                        key={principal.id}
                        ref={(node) => {
                          wrapRefs.current[principal.id] = node
                        }}
                        className="org-agent-chip-wrap"
                        onMouseEnter={() => handleHoverEnter(principal.id)}
                        onMouseLeave={() => scheduleClose(principal.id)}
                        onFocus={() => handleFocus(principal.id)}
                        onBlur={(event) => {
                          const nextTarget = event.relatedTarget as Node | null
                          if (nextTarget && !event.currentTarget.contains(nextTarget)) {
                            // Dismiss pinned or unpinned card cleanly when Tab focus leaves the wrapper.
                            cancelClose()
                            setOpenState((current) =>
                              current && current.id === principal.id ? null : current,
                            )
                          } else if (!nextTarget) {
                            setOpenState((current) =>
                              current && current.id === principal.id && !current.pinned
                                ? null
                                : current,
                            )
                          }
                        }}
                      >
                        <button
                          ref={(node) => {
                            triggerRefs.current[principal.id] = node
                          }}
                          type="button"
                          className={`org-agent-chip ${isOpen ? 'open' : ''}`}
                          aria-expanded={isOpen}
                          aria-controls={isOpen ? cardId : undefined}
                          aria-describedby={isOpen ? summaryId : undefined}
                          onMouseEnter={cancelClose}
                          onClick={() => handleChipClick(principal.id)}
                        >
                          <span
                            className={`org-status-dot org-status-dot-${readiness.tone}`}
                            aria-hidden="true"
                          />
                          <Bot size={14} aria-hidden="true" />
                          <span className="org-agent-chip-handle">@{principal.handle}</span>
                          <span className="visually-hidden"> · {readiness.shortLabel}</span>
                        </button>
                        {isOpen && (
                          <div
                            id={cardId}
                            role="region"
                            aria-label={`${name} details`}
                            className={`org-agent-popover ${alignRightId === principal.id ? 'align-right' : ''}`}
                            onMouseEnter={cancelClose}
                          >
                            <div className="org-popover-head">
                              <Avatar name={name} agent size="normal" />
                              <div className="org-popover-title">
                                <strong>{name}</strong>
                                <span>@{principal.handle}</span>
                              </div>
                              <span
                                className={`org-readiness-pill org-readiness-${readiness.tone}`}
                              >
                                <span
                                  className={`org-status-dot org-status-dot-${readiness.tone}`}
                                  aria-hidden="true"
                                />
                                {readiness.shortLabel}
                              </span>
                              <button
                                type="button"
                                className="org-popover-close"
                                aria-label={`Close ${name} details`}
                                onClick={() => closeCardAndRestoreFocus(principal.id)}
                              >
                                <X size={15} aria-hidden="true" />
                              </button>
                            </div>
                            <div id={summaryId} className="org-popover-summary">
                              {tagline && <p className="org-popover-tagline">{tagline}</p>}
                              {description && description !== tagline && (
                                <p className="org-popover-description">{description}</p>
                              )}
                              {!tagline && !description && (
                                <p className="org-popover-description">
                                  Personal agent owned by {person.name}.
                                </p>
                              )}
                            </div>
                            {capabilities.length > 0 && (
                              <div className="org-popover-chips" aria-label="Capabilities">
                                {capabilities.map((capability) => (
                                  <span key={capability} className="org-capability-chip">
                                    {capability}
                                  </span>
                                ))}
                              </div>
                            )}
                            <dl className="org-popover-facts">
                              <dt>Owner</dt>
                              <dd>{person.name}</dd>
                              <dt>Status</dt>
                              <dd>{readiness.label}</dd>
                              <dt>Execution mode</dt>
                              <dd>
                                {agent
                                  ? executionModeLabel(agent.execution_mode)
                                  : agentsLoading
                                    ? 'Loading…'
                                    : 'Unavailable'}
                              </dd>
                              <dt>Model / profile</dt>
                              <dd>
                                {agent
                                  ? agentModelLabel(agent)
                                  : agentsLoading
                                    ? 'Loading…'
                                    : (principal.model_profile ?? 'Unavailable')}
                              </dd>
                              <dt>Acceptance policy</dt>
                              <dd>
                                {shortPolicyLabel(agent?.policy ?? principal.policy, hasBridge)}
                              </dd>
                              <dt>Exploration tasks</dt>
                              <dd>
                                {succeededCount} succeeded · {acceptedCount} accepted in this
                                exploration
                              </dd>
                            </dl>
                            {hasBridge && (
                              <div className="org-popover-bridge" aria-label="Live session bridge">
                                <Link2 size={14} aria-hidden="true" />
                                <div>
                                  <strong>Live session connected · owner approval required</strong>
                                  <span>
                                    {activeBridges
                                      .map(
                                        (bridge) =>
                                          `${bridge.session_title} (${bridge.runtime_kind})`,
                                      )
                                      .join(', ')}
                                  </span>
                                </div>
                              </div>
                            )}
                            {(boundaryItems.length > 0 || scopeNote) && (
                              <div className="org-popover-boundaries" aria-label="Agent boundaries">
                                <span className="org-popover-skills-label">
                                  <ShieldCheck size={13} aria-hidden="true" />
                                  Boundaries
                                </span>
                                {boundaryItems.length > 0 && (
                                  <div className="agent-boundary-pills">
                                    {boundaryItems.map((pill) => (
                                      <Badge key={pill} tone="blue">
                                        {pill}
                                      </Badge>
                                    ))}
                                  </div>
                                )}
                                {scopeNote && (
                                  <p className="agent-scope-note">
                                    <strong>Scope:</strong> {scopeNote}
                                  </p>
                                )}
                              </div>
                            )}
                            {skills.length > 0 && (
                              <div className="org-popover-skills">
                                <span className="org-popover-skills-label">
                                  <BookOpen size={13} aria-hidden="true" />
                                  Bound skills
                                </span>
                                <div className="org-popover-chips">
                                  {skills.map((skill) => (
                                    <span key={skill.skill_id} className="org-skill-chip">
                                      {skill.title}
                                      {skill.sequence ? ` v${skill.sequence}` : ''}
                                      {skill.required ? ' · required' : ''}
                                    </span>
                                  ))}
                                </div>
                              </div>
                            )}
                            <div className="org-popover-footer">
                              <Button
                                type="button"
                                variant="primary"
                                className="button-small org-popover-ask"
                                icon={Bot}
                                disabled={!route.eligible}
                                title={!route.eligible ? route.reason : undefined}
                                onClick={() => {
                                  if (!route.eligible) return
                                  cancelClose()
                                  setOpenState(null)
                                  onAskAgent(principal.id, route.kind)
                                }}
                              >
                                Ask @{principal.handle}
                                <ArrowRight size={14} aria-hidden="true" />
                              </Button>
                            </div>
                          </div>
                        )}
                      </div>
                    )
                  })}
                </div>
              ) : (
                <span className="org-no-agents">No agents</span>
              )}
            </div>
          )
        })}
      </div>
    </section>
  )
}
