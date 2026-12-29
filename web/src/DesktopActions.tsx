import { useState } from 'react'
import { Link2, Paperclip, Play, Square } from 'lucide-react'
import { Badge, Button } from './components'
import { desktopError, useDesktop, useDesktopBridge, type DesktopAttachment } from './desktop'
import { useToast } from './hooks'

/** Places exact published evidence in the private composer of the MarkovStudio session beside it. */
export function UseInSession({
  item,
  variant = 'secondary',
}: {
  item: DesktopAttachment
  variant?: 'primary' | 'secondary' | 'ghost'
}) {
  const context = useDesktop()
  const bridge = useDesktopBridge()
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  if (!bridge) return null
  const session = context?.session
  return (
    <Button
      type="button"
      variant={variant}
      icon={Paperclip}
      loading={busy}
      disabled={!session}
      title={session ? `Attach to “${session.title}”` : 'Open a MarkovStudio session first.'}
      onClick={() => {
        setBusy(true)
        bridge
          .attach(item)
          .catch((error) => toast(desktopError(error), true))
          .finally(() => setBusy(false))
      }}
    >
      Use in my session
    </Button>
  )
}

/** Links the MarkovStudio session beside this view to an exploration, so it reopens here. */
export function SessionLink({ workspace }: { workspace: string }) {
  const context = useDesktop()
  const bridge = useDesktopBridge()
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  if (!bridge || !context?.session) return null
  if (context.session.workspace === workspace)
    return (
      <Badge tone="sage">
        <Link2 size={12} />
        Linked to {context.session.title}
      </Badge>
    )
  return (
    <Button
      type="button"
      variant="secondary"
      icon={Link2}
      loading={busy}
      title={`Reopen this exploration with “${context.session.title}”. Nothing is published.`}
      onClick={() => {
        setBusy(true)
        bridge
          .link(workspace)
          .then(() => toast('This session now opens with this exploration.'))
          .catch((error) => toast(desktopError(error), true))
          .finally(() => setBusy(false))
      }}
    >
      Link to my session
    </Button>
  )
}

/** Receives this agent's requests with the runtime of the current MarkovStudio location. */
export function AgentRuntime({ agent, project }: { agent: string; project: string }) {
  const context = useDesktop()
  const bridge = useDesktopBridge()
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  if (!bridge || !context) return null
  const job = context.jobs.find(
    (item) => item.agent === agent && !['stopped', 'blocked'].includes(item.status),
  )
  const where = context.runtimeName ?? 'this computer'
  const run = (action: () => Promise<unknown>, done: string) => {
    setBusy(true)
    action()
      .then(() => toast(done))
      .catch((error) => toast(desktopError(error), true))
      .finally(() => setBusy(false))
  }
  return (
    <div className="desktop-runtime">
      <small>
        {job
          ? `Receiving requests on ${where} · ${job.status.replaceAll('_', ' ')}`
          : `Runs with MarkovStudio on ${where}`}
        {job?.error ? ` · ${job.error}` : ''}
      </small>
      {job ? (
        <Button
          type="button"
          variant="ghost"
          icon={Square}
          loading={busy}
          onClick={() => run(() => bridge.stopAgent(agent), 'It stops after the current task.')}
        >
          Stop after current task
        </Button>
      ) : (
        <Button
          type="button"
          variant="secondary"
          icon={Play}
          loading={busy}
          onClick={() =>
            run(() => bridge.runAgent(agent, project), `Receiving requests on ${where}.`)
          }
        >
          Receive requests here
        </Button>
      )}
    </div>
  )
}
