import type { ReactNode } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { ArrowRight, Check, ExternalLink } from 'lucide-react'
import { api, fullDate, timeAgo } from '../api'
import { Button, CopyButton, Loading } from '../components'
import { useApp } from '../context'
import { useSetup } from '../setup'
import type { Publication } from '../research/types'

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

export function GetStartedPage() {
  const { me, project, projectId } = useApp()
  const setup = useSetup()
  const navigate = useNavigate()
  const publications = useQuery({
    queryKey: ['research-publications', setup.example?.id],
    queryFn: () =>
      api<Publication[]>(`/workspaces/${setup.example!.id}/research/publications?limit=500`),
    enabled: !!setup.example,
  })
  if (!setup.ready || !project) return <Loading text="Checking your setup…" />
  const figure = publications.data?.find((p) => p.kind === 'figure')
  const origin = window.location.origin
  const target = setup.example ?? project.workspaces.find((w) => w.current_checkpoint_id)
  const figures = setup.example
    ? `/explorations/${setup.example.id}?tab=research&studio=figures`
    : undefined
  return (
    <div className="page start-page">
      <div className="page-heading">
        <div>
          <span className="eyebrow">About 20 minutes</span>
          <h1>Get started</h1>
          <p>
            Four steps from a fresh account to a shared, traceable result. Each step checks itself
            off from what this server actually records.
          </p>
        </div>
        <div className="start-progress" aria-label={`${setup.done} of ${setup.total} steps done`}>
          <strong>
            {setup.done}/{setup.total}
          </strong>
          <span>steps done</span>
        </div>
      </div>
      <ol className="start-steps">
        <Step
          number={1}
          title="Connect your terminal"
          done={setup.completed.terminal}
          status={
            setup.tokens.length
              ? setup.tokens
                  .slice(0, 3)
                  .map((t) => `${t.name} · expires ${fullDate(t.expires_at)}`)
                  .join(' · ')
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
            On a machine without a browser, add <code>--no-browser</code> and open the printed link
            here. Inside a clone you can also prefix commands with <code>uv run</code> instead of
            installing.
          </p>
        </Step>
        <Step
          number={2}
          title="Run the research example from your machine"
          done={setup.completed.example}
        >
          <p>
            Publishes a small analytic study (explicit Euler for y′ = −y), runs three tiny
            integrations on <em>your</em> machine, and shares their results and two figures here. It
            checks the workflow, not a scientific claim.
          </p>
          <Commands
            value={`mkdir markov-example && cd markov-example\nmarkov studio example --project ${projectId} --execute-local --yes`}
          />
          {figures && (
            <Button variant="secondary" onClick={() => navigate(figures)}>
              Open the example figures
              <ArrowRight size={15} />
            </Button>
          )}
        </Step>
        <Step
          number={3}
          title="Ask an agent about the evidence"
          done={setup.completed.ask}
          status={
            setup.asked
              ? 'Results arrive in your Inbox with their exact inputs attached.'
              : undefined
          }
        >
          <p>
            Open a figure, select a point, and choose <b>Request agent analysis</b>. The agent
            receives the frozen figure and results, not a screenshot or a summary.
          </p>
          {setup.analyst && setup.example && figure ? (
            <>
              <Commands
                value={`markov studio ask ${setup.example.id} @${setup.analyst.handle} \\\n  "Which step count reaches an absolute error below 1e-3?" --publication ${figure.id}\nmarkov task status TASK_ID --wait`}
              />
              <p className="start-hint">
                <code>--publication</code> freezes the figure into the request. Use the task{' '}
                <code>id</code> printed by the first command as <code>TASK_ID</code>.
              </p>
            </>
          ) : (
            setup.analyst &&
            target && (
              <Commands
                value={`markov ask @${setup.analyst.handle} "What is still untested here?" \\\n  --workspace ${target.id} --wait`}
              />
            )
          )}
          {figures ? (
            <Button variant="secondary" onClick={() => navigate(figures)}>
              Ask from a figure
              <ArrowRight size={15} />
            </Button>
          ) : (
            target && (
              <Button variant="secondary" onClick={() => navigate(`/explorations/${target.id}`)}>
                Open {target.title}
                <ArrowRight size={15} />
              </Button>
            )
          )}
        </Step>
        <Step
          number={4}
          title="Bring in a colleague"
          done={setup.completed.team}
          status={
            setup.completed.team ? `${setup.collaborators} people share this project.` : undefined
          }
        >
          <p>
            Invite a collaborator from <b>People &amp; agents</b>. They sign in with their own
            account, see the same explorations, and can address your agents directly.
          </p>
          <Button variant="secondary" onClick={() => navigate('/team')}>
            Invite from People &amp; agents
            <ArrowRight size={15} />
          </Button>
        </Step>
        <Step number={5} title="Connect your own compute" optional>
          <p>
            Run agent work on hardware you control: create an agent that uses your own environment,
            enroll this machine as its runner, and keep the runner open. Commands run only as named
            recipes that you configure, and only after you approve the exact command.
          </p>
          <Commands
            value={`markov agent create --project ${projectId} --name "${me.user.name.split(' ')[0]}'s workstation" --handle ${me.user.handle.slice(0, 25)}-local --connector\nmarkov runner enroll --agent AGENT_ID --name "$(hostname)"\nmarkov runner start`}
          />
          <p className="start-hint">
            Use the <code>id</code> printed by the first command as <code>AGENT_ID</code>. The
            runner reads its own <code>MARKOV_MODEL_*</code> settings; model keys never leave the
            machine.
          </p>
          {setup.runners.length > 0 && (
            <ul className="start-runners">
              {setup.runners.map((runner) => (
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
            {me.model.provider === 'mock'
              ? 'Deterministic test adapter (no model is called)'
              : `${me.model.name} (OpenAI-compatible)`}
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
