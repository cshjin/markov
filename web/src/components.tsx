import { lazy, Suspense } from 'react'
import {
  cloneElement,
  isValidElement,
  useCallback,
  useContext,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
} from 'react'
import { createPortal } from 'react-dom'
import type { ButtonHTMLAttributes, FormEvent, ReactNode } from 'react'
import {
  AlertCircle,
  ArrowRight,
  Bot,
  Check,
  CheckCircle2,
  ChevronRight,
  Copy,
  Inbox,
  LoaderCircle,
  X,
} from 'lucide-react'
import type { LucideIcon } from 'lucide-react'
import { useToast } from './hooks'
import { DialogToastHostContext, ToastContext } from './notifications'

export function Logo({ compact = false }: { compact?: boolean }) {
  return (
    <span className="brand">
      <img src="/markov.svg" alt="" width={31} height={31} />
      {!compact && (
        <span>
          markov<span className="brand-dot">.</span>
        </span>
      )}
    </span>
  )
}

export function Avatar({
  name = '?',
  agent = false,
  size = 'normal',
  tone,
}: {
  name?: string
  agent?: boolean
  size?: 'small' | 'normal' | 'large'
  tone?: string
}) {
  const initials = name
    .split(/[\s'-]+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((n) => n[0])
    .join('')
    .toUpperCase()
  const color = tone ?? (agent ? 'sage' : name.charCodeAt(0) % 2 ? 'peach' : 'lavender')
  return (
    <span
      className={`avatar avatar-${size} avatar-${color} ${agent ? 'avatar-agent' : ''}`}
      role="img"
      aria-label={name}
    >
      {agent ? (
        <Bot size={size === 'small' ? 14 : size === 'large' ? 24 : 18} strokeWidth={1.7} />
      ) : (
        initials
      )}
    </span>
  )
}

const statusLabels: Record<string, string> = {
  exploring: 'Exploring',
  review: 'In review',
  accepted: 'Accepted',
  archived: 'Archived',
  queued: 'Queued',
  approval_required: 'Needs approval',
  running: 'Working',
  succeeded: 'Completed',
  failed: 'Failed',
  cancelled: 'Cancelled',
  cancellation_requested: 'Stopping',
  reconciling: 'Outcome uncertain',
  pending: 'Needs response',
  changes_requested: 'Changes requested',
  unreviewed: 'Awaiting review',
  completed: 'Answered',
  declined: 'Declined',
  active: 'Active',
  paused: 'Paused',
  exhausted: 'Exhausted',
  expired: 'Expired',
}
export function Status({ value, dot = true }: { value: string; dot?: boolean }) {
  return (
    <span className={`status status-${value}`}>
      {dot && <span className={value === 'running' ? 'status-dot pulse' : 'status-dot'} />}
      {statusLabels[value] ?? value.replaceAll('_', ' ')}
    </span>
  )
}

export function Badge({ children, tone = 'neutral' }: { children: ReactNode; tone?: string }) {
  return <span className={`badge badge-${tone}`}>{children}</span>
}

export function Button({
  children,
  variant = 'primary',
  loading,
  icon: Icon,
  className = '',
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: 'primary' | 'secondary' | 'ghost' | 'danger'
  loading?: boolean
  icon?: LucideIcon
}) {
  return (
    <button
      {...props}
      className={`button button-${variant} ${className}`}
      disabled={loading || props.disabled}
    >
      {loading ? <LoaderCircle size={16} className="spin" /> : Icon ? <Icon size={16} /> : null}
      {children}
    </button>
  )
}

export function IconButton({
  label,
  icon: Icon,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { label: string; icon: LucideIcon }) {
  return (
    <button className="icon-button" aria-label={label} title={label} {...props}>
      <Icon size={18} />
    </button>
  )
}

const MarkdownLazy = lazy(() => import('./Markdown'))

export function Markdown({ children, compact = false }: { children: string; compact?: boolean }) {
  return (
    <Suspense
      fallback={
        <p className="muted">{children.length > 280 ? children.slice(0, 280) + '…' : children}</p>
      }
    >
      <MarkdownLazy compact={compact}>{children}</MarkdownLazy>
    </Suspense>
  )
}

export function Empty({
  icon: Icon = Inbox,
  title,
  children,
  action,
}: {
  icon?: LucideIcon
  title: string
  children?: ReactNode
  action?: ReactNode
}) {
  return (
    <div className="empty-state">
      <span className="empty-icon">
        <Icon size={27} strokeWidth={1.5} />
      </span>
      <h3>{title}</h3>
      {children && <p>{children}</p>}
      {action}
    </div>
  )
}

export function Loading({ text = 'Getting things ready…' }: { text?: string }) {
  return (
    <div className="loading-state" role="status">
      <LoaderCircle size={23} className="spin" />
      <span>{text}</span>
    </div>
  )
}

export function ErrorState({ error, retry }: { error: unknown; retry?: () => void }) {
  return (
    <div className="error-state" role="alert">
      <AlertCircle size={24} />
      <h3>Something needs another look</h3>
      <p>{error instanceof Error ? error.message : 'Unable to load this view.'}</p>
      {retry && (
        <Button variant="secondary" onClick={retry}>
          Try again
        </Button>
      )}
    </div>
  )
}

export function Dialog({
  title,
  description,
  children,
  onClose,
  wide = false,
  drawer = false,
}: {
  title: string
  description?: string
  children: ReactNode
  onClose: () => void
  wide?: boolean
  drawer?: boolean
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const toastHostRef = useRef<HTMLDivElement>(null)
  const { push: pushToastHost, pop: popToastHost } = useContext(DialogToastHostContext)
  const titleId = useId()
  useEffect(() => {
    const node = ref.current
    if (node && !node.open) node.showModal()
    const host = toastHostRef.current
    if (host) pushToastHost(host)
    return () => {
      if (host) popToastHost(host)
      node?.close()
    }
  }, [pushToastHost, popToastHost])
  return (
    <dialog
      ref={ref}
      className={`dialog ${wide ? 'dialog-wide' : ''} ${drawer ? 'dialog-drawer' : ''}`}
      aria-labelledby={titleId}
      onCancel={(e) => {
        if (e.target !== e.currentTarget) return
        e.stopPropagation()
        e.preventDefault()
        onClose()
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose()
      }}
    >
      <div className="dialog-inner">
        <header className="dialog-header">
          <div>
            <h2 id={titleId}>{title}</h2>
            {description && <p>{description}</p>}
          </div>
          <IconButton icon={X} label="Close dialog" onClick={onClose} />
        </header>
        <div className="dialog-body">{children}</div>
      </div>
      <div ref={toastHostRef} className="dialog-toast-host" onClick={(e) => e.stopPropagation()} />
    </dialog>
  )
}

export function Field({
  label,
  hint,
  children,
}: {
  label: string
  hint?: string
  children: ReactNode
}) {
  const id = useId()
  const control =
    isValidElement<{ 'aria-labelledby'?: string; 'aria-describedby'?: string }>(children) &&
    typeof children.type === 'string' &&
    ['input', 'textarea', 'select'].includes(children.type)
      ? cloneElement(children, {
          'aria-labelledby': `${id}-label`,
          ...(hint ? { 'aria-describedby': `${id}-hint` } : {}),
        })
      : children
  return (
    <label className="field">
      <span id={`${id}-label`} className="field-label">
        {label}
      </span>
      {control}
      {hint && (
        <span id={`${id}-hint`} className="field-hint">
          {hint}
        </span>
      )}
    </label>
  )
}

export function Form({
  children,
  onSubmit,
}: {
  children: ReactNode
  onSubmit: (event: FormEvent<HTMLFormElement>) => void
}) {
  return (
    <form className="form-stack" onSubmit={onSubmit}>
      {children}
    </form>
  )
}

export function SectionHeading({
  title,
  eyebrow,
  action,
  count,
}: {
  title: string
  eyebrow?: string
  action?: ReactNode
  count?: number
}) {
  return (
    <div className="section-heading">
      <div>
        {eyebrow && <span className="eyebrow">{eyebrow}</span>}
        <h2>
          {title}
          {count !== undefined && <span className="heading-count">{count}</span>}
        </h2>
      </div>
      {action}
    </div>
  )
}

export function TextLink({ children, onClick }: { children: ReactNode; onClick: () => void }) {
  return (
    <button className="text-link" onClick={onClick}>
      {children}
      <ArrowRight size={14} />
    </button>
  )
}

type Toast = { id: number; message: string; error?: boolean }
export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([])
  const [dialogHosts, setDialogHosts] = useState<HTMLDivElement[]>([])
  const notify = useCallback((message: string, error = false) => {
    const id = Date.now() + Math.random()
    setToasts((current) => [...current.slice(-3), { id, message, error }])
    window.setTimeout(
      () => setToasts((current) => current.filter((t) => t.id !== id)),
      error ? 8000 : 4500,
    )
  }, [])
  const pushDialogHost = useCallback((node: HTMLDivElement) => {
    setDialogHosts((current) => [...current.filter((item) => item !== node), node])
  }, [])
  const popDialogHost = useCallback((node: HTMLDivElement) => {
    setDialogHosts((current) => current.filter((item) => item !== node))
  }, [])
  const dialogHostRegistry = useMemo(
    () => ({ push: pushDialogHost, pop: popDialogHost }),
    [pushDialogHost, popDialogHost],
  )
  const activeHost = dialogHosts.length ? dialogHosts[dialogHosts.length - 1] : null
  const toastsMarkup = (
    <div className="toasts" aria-live="polite" aria-atomic="false">
      {toasts.map((toast) => (
        <div className={`toast ${toast.error ? 'toast-error' : ''}`} key={toast.id}>
          {toast.error ? <AlertCircle size={18} /> : <CheckCircle2 size={18} />}
          <span>{toast.message}</span>
          <button
            type="button"
            aria-label="Dismiss notification"
            onClick={() => setToasts((current) => current.filter((t) => t.id !== toast.id))}
          >
            <X size={15} />
          </button>
        </div>
      ))}
    </div>
  )
  return (
    <ToastContext.Provider value={notify}>
      <DialogToastHostContext.Provider value={dialogHostRegistry}>
        {children}
        {activeHost && activeHost.isConnected
          ? createPortal(toastsMarkup, activeHost)
          : toastsMarkup}
      </DialogToastHostContext.Provider>
    </ToastContext.Provider>
  )
}
async function copyTextToClipboard(value: string): Promise<boolean> {
  if (
    typeof navigator !== 'undefined' &&
    navigator.clipboard &&
    typeof navigator.clipboard.writeText === 'function'
  ) {
    try {
      await navigator.clipboard.writeText(value)
      return true
    } catch {
      // Fall back to execCommand on plain HTTP origins or restricted clipboard permissions.
    }
  }
  if (typeof document === 'undefined') return false
  const openDialogs = Array.from(document.querySelectorAll('dialog[open]'))
  const host = openDialogs[openDialogs.length - 1] ?? document.body
  if (!host) return false
  const textarea = document.createElement('textarea')
  textarea.value = value
  textarea.readOnly = true
  textarea.setAttribute('aria-hidden', 'true')
  textarea.style.position = 'fixed'
  textarea.style.top = '0'
  textarea.style.left = '-9999px'
  textarea.style.opacity = '0'
  const previouslyFocused =
    document.activeElement instanceof HTMLElement ? document.activeElement : null
  host.appendChild(textarea)
  try {
    textarea.focus({ preventScroll: true })
    textarea.select()
    textarea.setSelectionRange(0, value.length)
    return document.execCommand('copy')
  } catch {
    return false
  } finally {
    textarea.remove()
    previouslyFocused?.focus({ preventScroll: true })
  }
}

export function CopyButton({ value, label = 'Copy' }: { value: string; label?: string }) {
  const [copied, setCopied] = useState(false)
  const timerRef = useRef<number | null>(null)
  const toast = useToast()

  useEffect(() => {
    setCopied(false)
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current)
      timerRef.current = null
    }
  }, [value])

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) window.clearTimeout(timerRef.current)
    }
  }, [])

  const text = copied ? 'Copied' : label
  return (
    <button
      type="button"
      className="copy-button"
      title={text}
      aria-label={text}
      onClick={() => {
        void copyTextToClipboard(value).then((ok) => {
          if (ok) {
            setCopied(true)
            if (timerRef.current !== null) window.clearTimeout(timerRef.current)
            timerRef.current = window.setTimeout(() => {
              setCopied(false)
              timerRef.current = null
            }, 2000)
          } else {
            toast('Clipboard unavailable. Select and copy the text manually.', true)
          }
        })
      }}
    >
      {copied ? <Check size={14} aria-hidden="true" /> : <Copy size={14} aria-hidden="true" />}
      {text}
    </button>
  )
}

export function Breadcrumb({ items }: { items: string[] }) {
  return (
    <div className="breadcrumb">
      {items.map((item, i) => (
        <span key={`${item}-${i}`}>
          {i > 0 && <ChevronRight size={13} />}
          {item}
        </span>
      ))}
    </div>
  )
}
