import { useEffect, useRef, useState } from 'react'
import {
  AlertTriangle,
  Code2,
  Download,
  LoaderCircle,
  Maximize2,
  Minus,
  Plus,
  RefreshCw,
  RotateCcw,
} from 'lucide-react'
import { downloadTextFile } from './api'
import { CopyButton, Dialog } from './components'
import {
  detectMermaidDiagramLabel,
  MERMAID_MAX_CHARS,
  sanitizeMermaidSvg,
} from './scientificMarkdown'

type MermaidInstance = typeof import('mermaid').default

const ZOOM_LEVELS = [50, 75, 100, 125, 150, 200] as const
const DEFAULT_ZOOM_INDEX = ZOOM_LEVELS.indexOf(100)

class MermaidLoadError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'MermaidLoadError'
  }
}

let mermaidLoaderPromise: Promise<MermaidInstance> | null = null
let mermaidRenderQueue: Promise<void> = Promise.resolve()
let mermaidRenderSeq = 0

function loadMermaid(): Promise<MermaidInstance> {
  if (!mermaidLoaderPromise) {
    mermaidLoaderPromise = import('mermaid')
      .then((mod) => {
        const mermaid = mod.default
        mermaid.initialize({
          startOnLoad: false,
          securityLevel: 'strict',
          theme: 'base',
          maxTextSize: MERMAID_MAX_CHARS,
          imageLabels: false,
          suppressErrorRendering: true,
          fontFamily: "'Geist Variable', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif",
          themeVariables: {
            background: '#ffffff',
            primaryColor: '#eef4f0',
            primaryTextColor: '#1e2421',
            primaryBorderColor: '#2b4c3d',
            lineColor: '#2b4c3d',
            secondaryColor: '#f7f6f1',
            secondaryTextColor: '#1e2421',
            secondaryBorderColor: '#5e6a64',
            tertiaryColor: '#ffffff',
            tertiaryTextColor: '#1e2421',
            tertiaryBorderColor: '#d9d6cc',
            mainBkg: '#eef4f0',
            nodeBorder: '#2b4c3d',
            nodeTextColor: '#1e2421',
            clusterBkg: '#f7f6f1',
            clusterBorder: '#d9d6cc',
            titleColor: '#1e2421',
            edgeLabelBackground: '#ffffff',
            flowchartEdgeLabelColor: '#1e2421',
            actorBkg: '#eef4f0',
            actorBorder: '#2b4c3d',
            actorTextColor: '#1e2421',
            actorLineColor: '#5e6a64',
            signalColor: '#1e2421',
            signalTextColor: '#1e2421',
            labelBoxBkgColor: '#f7f6f1',
            labelBoxBorderColor: '#d9d6cc',
            labelTextColor: '#1e2421',
            noteBkgColor: '#f7f6f1',
            noteBorderColor: '#d9d6cc',
            noteTextColor: '#1e2421',
          },
        })
        return mermaid
      })
      .catch((err) => {
        // Clear rejected promise so subsequent renders or Retry clicks can reload Mermaid.
        mermaidLoaderPromise = null
        throw new MermaidLoadError(formatSingleLineError(err))
      })
  }
  return mermaidLoaderPromise
}

function enqueueMermaidRender<T>(work: () => Promise<T>): Promise<T> {
  const next = mermaidRenderQueue.then(work, work)
  mermaidRenderQueue = next.then(
    () => undefined,
    () => undefined,
  )
  return next
}

function cleanupStrayMermaidNodes(id: string): void {
  if (typeof document === 'undefined') return
  for (const candidate of [id, `d${id}`]) {
    const stray = document.getElementById(candidate)
    if (stray && stray.parentElement === document.body) {
      stray.remove()
    }
  }
}

function formatSingleLineError(error: unknown): string {
  const raw =
    error instanceof Error
      ? error.message
      : typeof error === 'string'
        ? error
        : 'Diagram syntax error'
  const firstLine = raw.split(/\r?\n/)[0]?.replace(/\s+/g, ' ').trim() ?? ''
  if (!firstLine) return 'Diagram syntax error'
  return firstLine.length > 160 ? `${firstLine.slice(0, 157)}…` : firstLine
}

function extractViewBoxWidth(svgEl: SVGElement): number {
  const raw = svgEl.getAttribute('viewBox')
  if (raw) {
    const parts = raw
      .trim()
      .split(/[\s,]+/)
      .map((part) => Number.parseFloat(part))
    if (parts.length === 4 && Number.isFinite(parts[2]) && parts[2] > 0) {
      return parts[2]
    }
  }
  const attrW = Number.parseFloat(svgEl.getAttribute('width') ?? '')
  return Number.isFinite(attrW) && attrW > 0 ? attrW : 640
}

function SanitizedSvgCanvas({
  svg,
  zoom,
  fitMode = false,
  className,
}: {
  svg: string
  zoom?: number
  fitMode?: boolean
  className: string
}) {
  const hostRef = useRef<HTMLDivElement>(null)
  const [stageInnerWidth, setStageInnerWidth] = useState<number | null>(null)

  // Measure modal stage width once open (and on resize) so Fit & % zoom share ONE consistent baseline.
  useEffect(() => {
    if (zoom === undefined) return
    const host = hostRef.current
    if (!host) return
    const measure = () => {
      const style = window.getComputedStyle(host)
      const padX =
        (Number.parseFloat(style.paddingLeft) || 0) + (Number.parseFloat(style.paddingRight) || 0)
      const inner = Math.max(160, Math.floor(host.clientWidth - padX))
      if (inner > 0) setStageInnerWidth((prev) => (prev === inner ? prev : inner))
    }
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(measure)
    observer.observe(host)
    return () => observer.disconnect()
  }, [zoom])

  useEffect(() => {
    const host = hostRef.current
    if (!host) return
    const parsed = new DOMParser().parseFromString(svg, 'image/svg+xml')
    const root = parsed.documentElement
    if (!root || root.localName.toLowerCase() !== 'svg') {
      host.replaceChildren()
      return
    }
    const imported = document.importNode(root, true) as unknown as SVGElement
    const naturalWidth = extractViewBoxWidth(imported)

    if (zoom === undefined) {
      // Inline preview: preserve natural diagram dimensions without blowing up compact graphs.
      imported.style.width = '100%'
      imported.style.maxWidth = `min(100%, ${Math.round(naturalWidth)}px)`
      imported.style.height = 'auto'
    } else {
      // Modal zoom: compute every zoom level against the single Fit baseline so `−` always shrinks
      // and `+` always grows, regardless of whether the diagram is narrower or wider than the modal.
      const fitBaseline =
        stageInnerWidth !== null ? Math.min(naturalWidth, stageInnerWidth) : naturalWidth
      const scaledWidth = Math.max(80, Math.round((fitBaseline * zoom) / 100))
      imported.style.width = `${scaledWidth}px`
      imported.style.maxWidth = fitMode ? '100%' : 'none'
      imported.style.height = 'auto'
    }

    host.replaceChildren(imported)
    return () => {
      host.replaceChildren()
    }
  }, [svg, zoom, fitMode, stageInnerWidth])

  return <div ref={hostRef} className={className} tabIndex={0} />
}

interface RenderState {
  status: 'loading' | 'ready' | 'error'
  svg: string | null
  error: string | null
  errorKind: 'load' | 'syntax' | null
  diagramLabel: string | null
}

export default function MermaidBlock({ code }: { code: string }) {
  const trimmedCode = code.trim()
  const detectedLabel = detectMermaidDiagramLabel(trimmedCode)
  const expandBtnRef = useRef<HTMLButtonElement>(null)
  const [view, setView] = useState<'diagram' | 'source'>('diagram')
  const [expanded, setExpanded] = useState(false)
  const [zoomIndex, setZoomIndex] = useState(DEFAULT_ZOOM_INDEX)
  const [fitMode, setFitMode] = useState(true)
  const [retrySeq, setRetrySeq] = useState(0)
  const [state, setState] = useState<RenderState>(() => ({
    status: 'loading',
    svg: null,
    error: null,
    errorKind: null,
    diagramLabel: detectedLabel,
  }))

  useEffect(() => {
    let cancelled = false

    if (!trimmedCode) {
      setState({
        status: 'error',
        svg: null,
        error: 'Mermaid diagram block is empty.',
        errorKind: 'syntax',
        diagramLabel: null,
      })
      return
    }

    if (code.length > MERMAID_MAX_CHARS) {
      setState({
        status: 'error',
        svg: null,
        error: `Diagram exceeds the ${MERMAID_MAX_CHARS.toLocaleString()}-character safety limit.`,
        errorKind: 'syntax',
        diagramLabel: detectMermaidDiagramLabel(trimmedCode),
      })
      return
    }

    setState({
      status: 'loading',
      svg: null,
      error: null,
      errorKind: null,
      diagramLabel: detectMermaidDiagramLabel(trimmedCode),
    })

    const renderId = `markov-mermaid-${++mermaidRenderSeq}`

    void enqueueMermaidRender(async () => {
      if (cancelled) return
      try {
        const mermaid = await loadMermaid()
        if (cancelled) return
        const result = await mermaid.render(renderId, trimmedCode)
        const label = detectMermaidDiagramLabel(trimmedCode, result.diagramType)
        const ariaLabel = label ? `Mermaid ${label} diagram` : 'Mermaid diagram'
        const cleanSvg = sanitizeMermaidSvg(result.svg, ariaLabel)
        if (!cancelled) {
          setState({
            status: 'ready',
            svg: cleanSvg,
            error: null,
            errorKind: null,
            diagramLabel: label,
          })
        }
      } catch (err) {
        if (!cancelled) {
          setState({
            status: 'error',
            svg: null,
            error: formatSingleLineError(err),
            errorKind: err instanceof MermaidLoadError ? 'load' : 'syntax',
            diagramLabel: detectMermaidDiagramLabel(trimmedCode),
          })
        }
      } finally {
        cleanupStrayMermaidNodes(renderId)
      }
    })

    return () => {
      cancelled = true
      cleanupStrayMermaidNodes(renderId)
    }
  }, [code, trimmedCode, retrySeq])

  const hasSvg = state.status === 'ready' && Boolean(state.svg)
  const showingSource = view === 'source' || state.status === 'error'
  const currentZoom = ZOOM_LEVELS[zoomIndex]

  const handleDownloadSvg = () => {
    if (!state.svg) return
    downloadTextFile('diagram.svg', state.svg, 'image/svg+xml')
  }

  const handleOpenExpanded = () => {
    setZoomIndex(DEFAULT_ZOOM_INDEX)
    setFitMode(true)
    setExpanded(true)
  }

  const handleCloseExpanded = () => {
    setExpanded(false)
    window.setTimeout(() => expandBtnRef.current?.focus(), 0)
  }

  return (
    <figure className="mermaid-figure">
      <div className="mermaid-toolbar">
        <div className="mermaid-toolbar-meta">
          <span className="mermaid-badge">Mermaid</span>
          {state.diagramLabel && <span className="mermaid-type-pill">{state.diagramLabel}</span>}
        </div>
        <div className="mermaid-toolbar-actions">
          <div className="mermaid-view-toggle" role="group" aria-label="Mermaid view mode">
            <button
              type="button"
              className={!showingSource ? 'active' : ''}
              aria-pressed={!showingSource}
              disabled={state.status === 'error'}
              onClick={() => setView('diagram')}
            >
              Diagram
            </button>
            <button
              type="button"
              className={showingSource ? 'active' : ''}
              aria-pressed={showingSource}
              onClick={() => setView('source')}
            >
              <Code2 size={13} aria-hidden="true" />
              Source
            </button>
          </div>
          <button
            ref={expandBtnRef}
            type="button"
            className="mermaid-action-btn"
            disabled={!hasSvg}
            onClick={handleOpenExpanded}
          >
            <Maximize2 size={13} aria-hidden="true" />
            Expand
          </button>
          <CopyButton value={code} label="Copy code" />
          <button
            type="button"
            className="mermaid-action-btn"
            disabled={!hasSvg}
            onClick={handleDownloadSvg}
          >
            <Download size={13} aria-hidden="true" />
            Download SVG
          </button>
        </div>
      </div>

      {state.status === 'error' && (
        <div className="mermaid-warning" role="status">
          <AlertTriangle size={15} aria-hidden="true" />
          <div>
            <strong>
              {state.errorKind === 'load'
                ? 'Could not load Mermaid renderer — showing source'
                : 'Could not render Mermaid diagram — showing source'}
            </strong>
            {state.error && <span className="mermaid-warning-reason">{state.error}</span>}
          </div>
          {state.errorKind === 'load' && (
            <button
              type="button"
              className="mermaid-action-btn mermaid-retry-btn"
              onClick={() => setRetrySeq((n) => n + 1)}
            >
              <RefreshCw size={13} aria-hidden="true" />
              Retry
            </button>
          )}
        </div>
      )}

      {showingSource ? (
        <pre className="mermaid-source" tabIndex={0}>
          <code>{code}</code>
        </pre>
      ) : state.status === 'loading' ? (
        <div className="mermaid-loading" role="status">
          <LoaderCircle size={16} className="spin" aria-hidden="true" />
          <span>Rendering Mermaid diagram…</span>
        </div>
      ) : state.svg ? (
        expanded ? (
          <div className="mermaid-expanded-placeholder" role="status">
            Viewing diagram in expanded modal…
          </div>
        ) : (
          <SanitizedSvgCanvas svg={state.svg} className="mermaid-canvas" />
        )
      ) : null}

      {expanded && state.svg && (
        <Dialog wide title="Mermaid diagram" onClose={handleCloseExpanded}>
          <div className="mermaid-modal">
            <div className="mermaid-modal-bar">
              <div
                className="mermaid-zoom-controls"
                role="group"
                aria-label="Diagram zoom controls"
              >
                <button
                  type="button"
                  className="mermaid-action-btn"
                  aria-label="Zoom out"
                  title="Zoom out"
                  disabled={zoomIndex <= 0}
                  onClick={() => {
                    setFitMode(false)
                    setZoomIndex((idx) => Math.max(0, idx - 1))
                  }}
                >
                  <Minus size={14} aria-hidden="true" />
                </button>
                <span className="mermaid-zoom-value" aria-live="polite">
                  {fitMode ? 'Fit (100%)' : `${currentZoom}%`}
                </span>
                <button
                  type="button"
                  className="mermaid-action-btn"
                  aria-label="Zoom in"
                  title="Zoom in"
                  disabled={zoomIndex >= ZOOM_LEVELS.length - 1}
                  onClick={() => {
                    setFitMode(false)
                    setZoomIndex((idx) => Math.min(ZOOM_LEVELS.length - 1, idx + 1))
                  }}
                >
                  <Plus size={14} aria-hidden="true" />
                </button>
                <button
                  type="button"
                  className="mermaid-action-btn"
                  disabled={fitMode && zoomIndex === DEFAULT_ZOOM_INDEX}
                  onClick={() => {
                    setZoomIndex(DEFAULT_ZOOM_INDEX)
                    setFitMode(true)
                  }}
                >
                  <RotateCcw size={13} aria-hidden="true" />
                  Fit
                </button>
              </div>
              <div className="mermaid-modal-actions">
                <CopyButton value={code} label="Copy code" />
                <button type="button" className="mermaid-action-btn" onClick={handleDownloadSvg}>
                  <Download size={13} aria-hidden="true" />
                  Download SVG
                </button>
              </div>
            </div>
            <SanitizedSvgCanvas
              svg={state.svg}
              zoom={currentZoom}
              fitMode={fitMode}
              className="mermaid-modal-stage"
            />
          </div>
        </Dialog>
      )}
    </figure>
  )
}
