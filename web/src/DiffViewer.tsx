import { useMemo, useState } from 'react'
import { compareLines, foldRows, lineEndings, unifiedItems } from './lineDiff'
import type { DiffLine } from './lineDiff'

function LineText({ text }: { text: string }) {
  const display = text.replace(/\r$/, '').replaceAll('\r', '␍')
  return (
    <code className="diff-line-text">
      {display.slice(0, 4000) || ' '}
      {display.length > 4000 && (
        <span className="diff-line-truncated"> … [line preview truncated]</span>
      )}
    </code>
  )
}

function LineNumber({ number, side }: { number?: number; side: 'Earlier' | 'Selected' }) {
  return (
    <span className="diff-line-num">
      {number !== undefined && (
        <>
          <span className="visually-hidden">{side} line </span>
          {number}
        </>
      )}
    </span>
  )
}

function Marker({ type }: { type: DiffLine['type'] }) {
  return (
    <span className="diff-line-marker">
      <span className="visually-hidden">
        {type === 'add' ? 'Added' : type === 'del' ? 'Removed' : 'Unchanged'}:{' '}
      </span>
      <span aria-hidden="true">{type === 'add' ? '+' : type === 'del' ? '−' : ' '}</span>
    </span>
  )
}

function SplitCell({ line, side }: { line?: DiffLine; side: 'old' | 'selected' }) {
  if (!line) return <div className="diff-line diff-gap" data-side={side} aria-hidden="true" />
  return (
    <div className={`diff-line ${line.type}`} data-side={side}>
      <LineNumber
        side={side === 'old' ? 'Earlier' : 'Selected'}
        number={side === 'old' ? line.oldLineNumber : line.newLineNumber}
      />
      <Marker type={line.type} />
      <LineText text={line.text} />
    </div>
  )
}

function UnifiedLine({ line }: { line: DiffLine }) {
  return (
    <div className={`diff-line diff-unified-line ${line.type}`}>
      <LineNumber side="Earlier" number={line.oldLineNumber} />
      <LineNumber side="Selected" number={line.newLineNumber} />
      <Marker type={line.type} />
      <LineText text={line.text} />
    </div>
  )
}

export function DiffViewer({
  oldText = '',
  newText = '',
  oldTitle = 'earlier',
  newTitle = 'selected',
  oldPresent = true,
  downloads,
}: {
  oldText?: string
  newText?: string
  oldTitle?: string
  newTitle?: string
  oldPresent?: boolean
  downloads?: {
    oldLabel: string
    newLabel: string
    onDownloadOld: () => void
    onDownloadNew: () => void
  }
}) {
  const [mode, setMode] = useState<'unified' | 'split'>('unified')
  const [expanded, setExpanded] = useState<Set<number>>(new Set())
  const comparison = useMemo(() => compareLines(oldText, newText), [oldText, newText])
  const preview = useMemo(() => foldRows(comparison.rows, expanded), [comparison.rows, expanded])
  const unified = useMemo(() => unifiedItems(preview.items), [preview.items])
  const toggle = (index: number) =>
    setExpanded((current) => {
      const next = new Set(current)
      if (next.has(index)) next.delete(index)
      else next.add(index)
      return next
    })
  return (
    <div className="diff-container">
      <div className="diff-header">
        <div className="diff-stats">
          <span>
            Comparing {oldTitle} → {newTitle}
          </span>
          {comparison.status !== 'limited' && (
            <>
              <span className="diff-stat-add">
                +{comparison.additions}
                <span className="visually-hidden"> added lines</span>
              </span>
              <span className="diff-stat-del">
                −{comparison.deletions}
                <span className="visually-hidden"> removed lines</span>
              </span>
            </>
          )}
        </div>
        <div className="segmented" role="group" aria-label="Diff layout">
          <button
            type="button"
            className={mode === 'unified' ? 'active' : ''}
            aria-pressed={mode === 'unified'}
            onClick={() => setMode('unified')}
          >
            Unified
          </button>
          <button
            type="button"
            className={mode === 'split' ? 'active' : ''}
            aria-pressed={mode === 'split'}
            onClick={() => setMode('split')}
          >
            Split
          </button>
        </div>
      </div>
      <div className="diff-source-notes">
        <span>
          Line endings: {oldTitle} {lineEndings(oldText)} · {newTitle} {lineEndings(newText)}
        </span>
        {!oldPresent && (
          <span>This path was not in the earlier checkpoint; the selected file is added.</span>
        )}
        {oldText && !oldText.endsWith('\n') && <span>No final newline in {oldTitle}.</span>}
        {newText && !newText.endsWith('\n') && <span>No final newline in {newTitle}.</span>}
      </div>
      {downloads && (
        <div className="diff-downloads">
          <button
            type="button"
            className="button button-secondary button-small"
            onClick={downloads.onDownloadOld}
          >
            {downloads.oldLabel}
          </button>
          <button
            type="button"
            className="button button-secondary button-small"
            onClick={downloads.onDownloadNew}
          >
            {downloads.newLabel}
          </button>
        </div>
      )}
      {comparison.status === 'limited' ? (
        <div className="info-callout" role="status">
          This comparison exceeds the inline diff budget. Download the two source versions for a
          full comparison.
        </div>
      ) : comparison.status === 'identical' ? (
        <div className="diff-empty" role="status">
          {!oldPresent && !newText ? 'Empty file added.' : 'No text changes.'}
        </div>
      ) : (
        <>
          <div className="diff-content" role="region" aria-label="Code diff viewer" tabIndex={0}>
            {mode === 'split' && (
              <div className="diff-split-row diff-pane-heading">
                <span>{oldTitle}</span>
                <span>{newTitle}</span>
              </div>
            )}
            {mode === 'split'
              ? preview.items.map((item) =>
                  item.kind === 'fold' ? (
                    <button
                      type="button"
                      key={`fold-${item.index}`}
                      className="diff-fold"
                      aria-expanded={item.expanded}
                      onClick={() => toggle(item.index)}
                    >
                      {item.expanded
                        ? 'Hide unchanged context'
                        : `Show ${item.count} unchanged lines`}
                    </button>
                  ) : (
                    <div className="diff-split-row" key={item.index}>
                      <SplitCell line={item.row.old} side="old" />
                      <SplitCell line={item.row.selected} side="selected" />
                    </div>
                  ),
                )
              : unified.slice(0, 5000).map((item) =>
                  item.kind === 'fold' ? (
                    <button
                      type="button"
                      key={`fold-${item.index}`}
                      className="diff-fold"
                      aria-expanded={item.expanded}
                      onClick={() => toggle(item.index)}
                    >
                      {item.expanded
                        ? 'Hide unchanged context'
                        : `Show ${item.count} unchanged lines`}
                    </button>
                  ) : (
                    <UnifiedLine key={item.key} line={item.line} />
                  ),
                )}
          </div>
          {(preview.truncated || (mode === 'unified' && unified.length > 5000)) && (
            <p className="diff-limit-note" role="status">
              Preview limited to 5,000 rows. Collapse unchanged context or download the full sources
              to inspect omitted rows.
            </p>
          )}
        </>
      )}
    </div>
  )
}
