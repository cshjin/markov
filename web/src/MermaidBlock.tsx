import { useEffect, useRef, useState } from 'react'
import {
  AlertTriangle,
  Code2,
  Download,
  LoaderCircle,
  Maximize2,
  Minus,
  Plus,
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

const MIN_ZOOM = 50
const MAX_ZOOM = 250
const ZOOM_STEP = 25

let mermaidLoaderPromise: Promise<MermaidInstance> | null = null
let mermaidRenderQueue: Promise<void> = Promise.resolve()
let mermaidRenderSeq = 0

function loadMermaid(): Promise<MermaidInstance> {
  if (!mermaidLoaderPromise) {
    mermaidLoaderPromise = import('mermaid').then((mod) => {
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
  className,
}: {
  svg: string
  zoom?: number
  className: string
}) {
  const hostRef = useRef<HTMLDivElement>(null)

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
    if (zoom !== undefined) {
      const naturalWidth = extractViewBoxWidth(imported)
      if (zoom === 100) {
        imported.style.width = `${Math.round(naturalWidth)}px`
        imported.style.maxWidth = '100%'
      } else {
        imported.style.width = `${Math.round((naturalWidth * zoom) / 100)}px`
        imported.style.maxWidth = 'none'
      }
      imported.style.height = 'auto'
    }
    host.replaceChildren(imported)
    return () => {
      host.replaceChildren()
    }
  }, [svg, zoom])

  return <div ref={hostRef} className={className} tabIndex={0} />
}

interface RenderState {
  status: 'loading' | 'ready' | 'error'
  svg: string | null
  error: string | null
  diagramLabel: string | null
}

export default function MermaidBlock({ code }: { code: string }) {
  const trimmedCode = code.trim()
  const detectedLabel = detectMermaidDiagramLabel(trimmedCode)
  const [view, setView] = useState<'diagram' | 'source'>('diagram')
  const [expanded, setExpanded] = useState(false)
  const [zoom, setZoom] = useState(100)
  const [state, setState] = useState<RenderState>(() => ({
    status: 'loading',
    svg: null,
    error: null,
    diagramLabel: detectedLabel,
  }))

  useEffect(() => {
    let cancelled = false

    if (!trimmedCode) {
      setState({
        status: 'error',
        svg: null,
        error: 'Mermaid diagram block is empty.',
        diagramLabel: null,
      })
      return
    }

    if (code.length > MERMAID_MAX_CHARS) {
      setState({
        status: 'error',
        svg: null,
        error: `Diagram exceeds the ${MERMAID_MAX_CHARS.toLocaleString()}-character safety limit.`,
        diagramLabel: detectMermaidDiagramLabel(trimmedCode),
      })
      return
    }

    setState({
      status: 'loading',
      svg: null,
      error: null,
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
            diagramLabel: label,
          })
        }
      } catch (err) {
        if (!cancelled) {
          setState({
            status: 'error',
            svg: null,
            error: formatSingleLineError(err),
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
  }, [code, trimmedCode])

  const hasSvg = state.status === 'ready' && Boolean(state.svg)
  const showingSource = view === 'source' || state.status === 'error'
  const handleDownloadSvg = () => {
    if (!state.svg) return
    downloadTextFile('diagram.svg', state.svg, 'image/svg+xml')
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
            type="button"
            className="mermaid-action-btn"
            disabled={!hasSvg}
            onClick={() => {
              setZoom(100)
              setExpanded(true)
            }}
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
            <strong>Could not render Mermaid diagram — showing source</strong>
            {state.error && <span className="mermaid-warning-reason">{state.error}</span>}
          </div>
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
        <SanitizedSvgCanvas svg={state.svg} className="mermaid-canvas" />
      ) : null}

      {expanded && state.svg && (
        <Dialog wide title="Mermaid diagram" onClose={() => setExpanded(false)}>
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
                  disabled={zoom <= MIN_ZOOM}
                  onClick={() => setZoom((z) => Math.max(MIN_ZOOM, z - ZOOM_STEP))}
                >
                  <Minus size={14} aria-hidden="true" />
                </button>
                <span className="mermaid-zoom-value" aria-live="polite">
                  {zoom}%
                </span>
                <button
                  type="button"
                  className="mermaid-action-btn"
                  aria-label="Zoom in"
                  title="Zoom in"
                  disabled={zoom >= MAX_ZOOM}
                  onClick={() => setZoom((z) => Math.min(MAX_ZOOM, z + ZOOM_STEP))}
                >
                  <Plus size={14} aria-hidden="true" />
                </button>
                <button
                  type="button"
                  className="mermaid-action-btn"
                  disabled={zoom === 100}
                  onClick={() => setZoom(100)}
                >
                  <RotateCcw size={13} aria-hidden="true" />
                  Reset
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
            <SanitizedSvgCanvas svg={state.svg} zoom={zoom} className="mermaid-modal-stage" />
          </div>
        </Dialog>
      )}
    </figure>
  )
}
