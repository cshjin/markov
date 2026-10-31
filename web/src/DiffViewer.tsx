import { useMemo, useState } from 'react'

export interface DiffLine {
  type: 'same' | 'add' | 'del'
  oldLineNumber?: number
  newLineNumber?: number
  text: string
}

function computeLineDiff(oldText: string, newText: string): DiffLine[] {
  const oldLines = oldText ? oldText.split('\n') : []
  const newLines = newText ? newText.split('\n') : []
  const m = oldLines.length
  const n = newLines.length

  if (m === 0 && n === 0) return []
  if (m === 0) {
    return newLines.map((line, idx) => ({
      type: 'add',
      newLineNumber: idx + 1,
      text: line,
    }))
  }
  if (n === 0) {
    return oldLines.map((line, idx) => ({
      type: 'del',
      oldLineNumber: idx + 1,
      text: line,
    }))
  }

  // Trim common prefix
  let prefix = 0
  while (prefix < m && prefix < n && oldLines[prefix] === newLines[prefix]) {
    prefix++
  }

  // Trim common suffix
  let suffix = 0
  while (
    suffix < m - prefix &&
    suffix < n - prefix &&
    oldLines[m - 1 - suffix] === newLines[n - 1 - suffix]
  ) {
    suffix++
  }

  const prefixLines: DiffLine[] = []
  for (let idx = 0; idx < prefix; idx++) {
    prefixLines.push({
      type: 'same',
      oldLineNumber: idx + 1,
      newLineNumber: idx + 1,
      text: oldLines[idx],
    })
  }

  const suffixLines: DiffLine[] = []
  for (let idx = 0; idx < suffix; idx++) {
    const oldIdx = m - suffix + idx
    const newIdx = n - suffix + idx
    suffixLines.push({
      type: 'same',
      oldLineNumber: oldIdx + 1,
      newLineNumber: newIdx + 1,
      text: oldLines[oldIdx],
    })
  }

  const midOld = oldLines.slice(prefix, m - suffix)
  const midNew = newLines.slice(prefix, n - suffix)
  const midM = midOld.length
  const midN = midNew.length

  const dp: number[][] = Array.from({ length: midM + 1 }, () => new Array(midN + 1).fill(0))
  for (let i = 0; i < midM; i++) {
    for (let j = 0; j < midN; j++) {
      if (midOld[i] === midNew[j]) {
        dp[i + 1][j + 1] = dp[i][j] + 1
      } else {
        dp[i + 1][j + 1] = Math.max(dp[i + 1][j], dp[i][j + 1])
      }
    }
  }

  const midResult: DiffLine[] = []
  let curI = midM
  let curJ = midN
  while (curI > 0 || curJ > 0) {
    if (curI > 0 && curJ > 0 && midOld[curI - 1] === midNew[curJ - 1]) {
      midResult.push({
        type: 'same',
        oldLineNumber: prefix + curI,
        newLineNumber: prefix + curJ,
        text: midOld[curI - 1],
      })
      curI--
      curJ--
    } else if (curJ > 0 && (curI === 0 || dp[curI][curJ - 1] >= dp[curI - 1][curJ])) {
      midResult.push({
        type: 'add',
        newLineNumber: prefix + curJ,
        text: midNew[curJ - 1],
      })
      curJ--
    } else if (curI > 0 && (curJ === 0 || dp[curI][curJ - 1] < dp[curI - 1][curJ])) {
      midResult.push({
        type: 'del',
        oldLineNumber: prefix + curI,
        text: midOld[curI - 1],
      })
      curI--
    }
  }
  midResult.reverse()

  return [...prefixLines, ...midResult, ...suffixLines]
}

export function DiffViewer({
  oldText,
  newText = '',
  oldTitle = 'earlier',
  newTitle = 'selected',
}: {
  oldText?: string
  newText?: string
  oldTitle?: string
  newTitle?: string
}) {
  const [mode, setMode] = useState<'unified' | 'split'>('unified')
  const diffLines = useMemo(() => computeLineDiff(oldText ?? '', newText), [oldText, newText])

  const stats = useMemo(() => {
    let additions = 0
    let deletions = 0
    for (const line of diffLines) {
      if (line.type === 'add') additions++
      else if (line.type === 'del') deletions++
    }
    return { additions, deletions }
  }, [diffLines])

  return (
    <div className="diff-container">
      <div className="diff-header">
        <div className="diff-stats">
          <span>Comparing {oldTitle} → {newTitle}</span>
          <span className="diff-stat-add">+{stats.additions}</span>
          <span className="diff-stat-del">-{stats.deletions}</span>
        </div>
        <div className="segmented">
          <button
            type="button"
            className={mode === 'unified' ? 'active' : ''}
            onClick={() => setMode('unified')}
          >
            Unified
          </button>
          <button
            type="button"
            className={mode === 'split' ? 'active' : ''}
            onClick={() => setMode('split')}
          >
            Split
          </button>
        </div>
      </div>

      <div className="diff-content" role="region" aria-label="Code diff viewer">
        {mode === 'unified' ? (
          <div className="diff-unified">
            {diffLines.map((line, idx) => (
              <div key={idx} className={`diff-unified-line ${line.type}`}>
                <span className="diff-line-num">{line.oldLineNumber ?? ''}</span>
                <span className="diff-line-num">{line.newLineNumber ?? ''}</span>
                <span className="diff-line-marker">
                  {line.type === 'add' ? '+' : line.type === 'del' ? '-' : ' '}
                </span>
                <span className="diff-line-text">{line.text || ' '}</span>
              </div>
            ))}
          </div>
        ) : (
          <div className="diff-split-grid">
            <div className="diff-split-pane">
              <h4>{oldTitle}</h4>
              <div className="diff-pane-lines">
                {diffLines
                  .filter((l) => l.type === 'del' || l.type === 'same')
                  .map((line, idx) => (
                    <div key={idx} className={`diff-unified-line ${line.type}`}>
                      <span className="diff-line-num">{line.oldLineNumber ?? ''}</span>
                      <span className="diff-line-marker">{line.type === 'del' ? '-' : ' '}</span>
                      <span className="diff-line-text">{line.text || ' '}</span>
                    </div>
                  ))}
              </div>
            </div>
            <div className="diff-split-pane">
              <h4>{newTitle}</h4>
              <div className="diff-pane-lines">
                {diffLines
                  .filter((l) => l.type === 'add' || l.type === 'same')
                  .map((line, idx) => (
                    <div key={idx} className={`diff-unified-line ${line.type}`}>
                      <span className="diff-line-num">{line.newLineNumber ?? ''}</span>
                      <span className="diff-line-marker">{line.type === 'add' ? '+' : ' '}</span>
                      <span className="diff-line-text">{line.text || ' '}</span>
                    </div>
                  ))}
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
