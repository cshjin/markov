import type { ReactNode } from 'react'
import { useNavigate } from 'react-router-dom'
import { ArrowRight, Check, ExternalLink } from 'lucide-react'
import { fullDate, timeAgo } from '../api'
import { Button, CopyButton, ErrorState, Loading } from '../components'
import { useApp } from '../context'
import { useOnboarding, useSetOnboardingVisibility, useSetupContext } from '../setup'

function Commands({ value }: { value: string }) {
  return (
    <div className="code-block start-commands">
      <pre>{value}</pre>
      <CopyButton value={value} label="Copy commands" />
    </div>
  )
}

function Step({
  number,
  title,
  done,
  optional = false,
  status,
  children,
}: {
  number: number
  title: string
  done?: boolean
  optional?: boolean
  status?: ReactNode
  children: ReactNode
}) {
  return (
    <li className={`start-step ${done ? 'start-step-done' : ''}`}>
      <span className="start-step-marker" aria-hidden="true">
        {done ? <Check size={16} strokeWidth={2.5} /> : number}
      </span>
      <div className="start-step-body">
        <div className="start-step-title">
          <h2>{title}</h2>
          {done ? (
            <span className="start-state start-state-done">Done</span>
          ) : optional ? (
            <span className="start-state">Optional</span>
          ) : (
            <span className="start-state start-state-todo">To do</span>
          )}
        </div>
        {children}
        {status && <p className="start-status">{status}</p>}
      </div>
    </li>
  )
}

/** Characters that are safe inside a double-quoted argument in any common shell. */
const shellSafe = (value: string) => value.replace(/[^A-Za-z0-9 ._-]/g, '').trim()

const sharing = (members: number) =>
  `${members} ${members === 1 ? 'person shares' : 'people share'} this project.`

export function GetStartedPage() {
  const { me, project, projectId } = useApp()
  const onboarding = useOnboarding({ interval: 5000, stopWhenHidden: false })
  const setSetupVisibility = useSetOnboardingVisibility()
  const { analyst, runners } = useSetupContext()
  const navigate = useNavigate()
  if (onboarding.error)
    return <ErrorState error={onboarding.error} retry={() => void onboarding.refetch()} />
  if (!onboarding.data || !project) return <Loading text="Checking your setup…" />
  const { steps, done, total } = onboarding.data
  const origin = window.location.origin
  const study = steps.study.workspace_id
  const figures = study ? `/explorations/${study}?tab=research&studio=figures` : undefined
  const owner = shellSafe(me.user.name.split(' ')[0]) || me.user.handle
  return (
    <div className="page start-page">
      <div className="page-heading">
        <div>
          <span className="eyebrow">About 20 minutes</span>
          <h1>Get started</h1>
          <p>
            Four steps from a fresh account to a shared, traceable result. A step is marked done
            only when this server has recorded that you did it.
          </p>
        </div>
        <div className="start-progress" aria-label={`${done} of ${total} steps done`}>
          <strong>
            {done}/{total}
          </strong>
          <span>steps done</span>
          {done < total && onboarding.data.onboarding_hidden && (
            <Button
              variant="secondary"
              loading={setSetupVisibility.isPending}
              onClick={() => setSetupVisibility.mutate(false)}
            >
              Show card on Home
            </Button>
          )}
        </div>
      </div>
      <ol className="start-steps">
        <Step
          number={1}
          title="Connect your terminal"
          done={steps.terminal.done}
          status={
            steps.terminal.clients.length
              ? `Signed in: ${steps.terminal.clients
                  .map((client) => `${client.name} (until ${fullDate(client.expires_at)})`)
                  .join(' · ')}`
              : undefined
          }
        >
          <p>
            The <code>markov</code> command works on your laptop, a workstation or a cluster node.
            Signing in shows a one-time code that you approve in this browser; your password never
            reaches the terminal.
          </p>
          <Commands
            value={`# Once, in a clone of the Markov repository (no admin rights needed)\nuv tool install .\n\n# Sign this machine in, then approve the code in this browser\nmarkov login --url ${origin}\nmarkov projects`}
          />
          <p className="start-hint">
            Use this address from a machine that reaches this server: your laptop through its SSH
            tunnel, or the server machine itself. On a machine without a browser, add{' '}
            <code>--no-browser</code> and open the printed link here. Inside a clone you can also
            prefix commands with <code>uv run</code> instead of installing.
          </p>
        </Step>
        <Step number={2} title="Run a study from your machine" done={steps.study.done}>
          <p>
            The example publishes a small, fully specified study (explicit Euler for y′ = −y),
            computes three integrations on <em>your</em> machine, and shares their results and two
            figures here. It checks the workflow, not a scientific claim. Your own study counts too.
          </p>
          <Commands
            value={`# In a folder outside your Markov clone\nmkdir -p markov-example && cd markov-example\nmarkov studio example --project ${projectId} --execute-local --yes`}
          />
          {figures && (
            <Button variant="secondary" onClick={() => navigate(figures)}>
              Open its figures
              <ArrowRight size={15} />
            </Button>
          )}
        </Step>
        <Step
          number={3}
          title="Ask an agent about the evidence"
          done={steps.ask.done}
          status={
            steps.ask.done
              ? 'Answers arrive in your Inbox with their exact inputs attached.'
              : undefined
          }
        >
          <p>
            In a figure, select a point, write a comment and choose <b>Save annotation</b>. Then
            choose <b>Request agent analysis</b> on that comment. The agent receives the frozen
            figure, the selected results and your comment, not a screenshot or a summary.
          </p>
          {analyst ? (
            study &&
            steps.study.figure_id && (
              <Commands
                value={`markov studio ask ${study} @${analyst.handle} \\\n  "Which step count reaches an absolute error below 1e-3?" \\\n  --publication ${steps.study.figure_id} --wait`}
              />
            )
          ) : (
            <>
              <p className="start-hint">
                No agent in this project can answer questions yet. Choose <b>Add your agent</b> in
                People &amp; agents, or create one from your terminal:
              </p>
              <Commands
                value={`markov agent create --project ${projectId} --name "${owner} agent" --handle ${me.user.handle.slice(0, 26)}-agent`}
              />
            </>
          )}
          <div className="start-actions">
            {figures && (
              <Button variant="secondary" onClick={() => navigate(figures)}>
                Ask from a figure
                <ArrowRight size={15} />
              </Button>
            )}
            {!analyst && (
              <Button variant="secondary" onClick={() => navigate('/team')}>
                Add your agent
                <ArrowRight size={15} />
              </Button>
            )}
          </div>
        </Step>
        <Step
          number={4}
          title="Work with a colleague"
          done={steps.team.done}
          status={
            steps.team.via === 'sent'
              ? `A colleague joined through your invitation. ${sharing(steps.team.members)}`
              : steps.team.via === 'joined'
                ? `You joined through an invitation. ${sharing(steps.team.members)}`
                : steps.team.pending
                  ? `${steps.team.pending === 1 ? 'Your invitation is' : `${steps.team.pending} invitations are`} waiting for a colleague to accept.`
                  : undefined
          }
        >
          <p>
            {steps.team.can_invite ? (
              <>
                Invite a collaborator from <b>People &amp; agents</b>. They sign in with their own
                account, see the same explorations, and can address your agents directly.
              </>
            ) : (
              <>
                Only the project owner can invite people. Ask them to send your colleague an
                invitation link.
              </>
            )}
          </p>
          {steps.team.can_invite && (
            <Button variant="secondary" onClick={() => navigate('/team')}>
              Invite from People &amp; agents
              <ArrowRight size={15} />
            </Button>
          )}
        </Step>
        <Step number={5} title="Connect your own compute" optional>
          <p>
            Run agent work on hardware you control: create an agent that uses your own environment,
            enroll this machine as its runner, and keep the runner open. Commands run only as named
            recipes that you configure, and only after you approve the exact command.
          </p>
          <Commands
            value={`markov agent create --project ${projectId} --name "${owner} workstation" --handle ${me.user.handle.slice(0, 20)}-workstation --connector\nmarkov runner enroll --agent AGENT_ID\nmarkov runner start`}
          />
          <p className="start-hint">
            Use the <code>id</code> printed by the first command as <code>AGENT_ID</code>. The
            runner reads its own <code>MARKOV_MODEL_*</code> settings; model keys never leave the
            machine.
          </p>
          {runners.length > 0 && (
            <ul className="start-runners">
              {runners.map((runner) => (
                <li key={runner.id}>
                  <span className={`start-dot ${runner.online ? 'online' : ''}`} />
                  <b>{runner.name}</b> for @{runner.agent.handle} ·{' '}
                  {runner.online ? 'online now' : `last seen ${timeAgo(runner.last_seen)}`}
                </li>
              ))}
            </ul>
          )}
        </Step>
      </ol>
      <section className="panel start-reference">
        <h2>Where things run</h2>
        <dl className="definition-list">
          <dt>This server</dt>
          <dd>
            <code>{origin}</code>
          </dd>
          <dt>Hosted agents</dt>
          <dd>
            {(() => {
              const realProfiles = (me.model.profiles ?? []).filter((p) => p.provider !== 'mock')
              if (me.model.provider === 'mock') {
                return realProfiles.length > 0
                  ? `Instance default uses deterministic test adapter; named profile(s) (${realProfiles.map((p) => p.key).join(', ')}) call configured real model endpoints`
                  : 'Deterministic test adapter (no model is called)'
              }
              return `${me.model.name} (OpenAI-compatible)${
                (me.model.profiles?.length ?? 0) > 0
                  ? ` · ${me.model.profiles!.length} named profile(s)`
                  : ''
              }`
            })()}
          </dd>
          <dt>Project ID</dt>
          <dd>
            <code>{projectId}</code>
          </dd>
        </dl>
        <p>
          The <b>Tutorial</b> in the Markov documentation (<code>docs/tutorial.md</code>) covers
          remote servers, SSH tunnels, HPC login and compute nodes, and troubleshooting.{' '}
          <a className="text-link" href="/v1/docs" target="_blank" rel="noreferrer">
            API reference <ExternalLink size={13} />
          </a>
        </p>
      </section>
    </div>
  )
}
