import { isValidElement, useEffect, useRef } from 'react'
import type { ReactNode } from 'react'
import 'katex/dist/katex.min.css'
import type { Components, Options } from 'react-markdown'
import ReactMarkdown from 'react-markdown'
import rehypeKatex from 'rehype-katex'
import remarkGfm from 'remark-gfm'
import { CopyButton } from './components'
import MermaidBlock from './MermaidBlock'
import { remarkScientificMath } from './scientificMarkdown'

const remarkPlugins: NonNullable<Options['remarkPlugins']> = [remarkGfm, remarkScientificMath]

const rehypePlugins: NonNullable<Options['rehypePlugins']> = [
  [
    rehypeKatex,
    {
      strict: 'ignore',
      throwOnError: false,
      trust: false,
      maxExpand: 200,
      maxSize: 10,
      errorColor: '#9e2a18',
    },
  ],
]

function extractText(node: ReactNode): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(extractText).join('')
  if (isValidElement<{ children?: ReactNode }>(node)) {
    return extractText(node.props.children)
  }
  return ''
}

function extractLanguage(className?: string): string {
  if (!className) return ''
  const match = className.match(/\blanguage-([a-zA-Z0-9_+#.-]+)/i)
  return match ? match[1].toLowerCase() : ''
}

const MarkdownPre: NonNullable<Components['pre']> = ({ children }) => {
  const onlyChild = Array.isArray(children) ? children[0] : children
  if (
    isValidElement<{ className?: string; children?: ReactNode }>(onlyChild) &&
    onlyChild.type === 'code'
  ) {
    const className = onlyChild.props.className
    const language = extractLanguage(className)
    const rawCode = extractText(onlyChild.props.children)
    const codeText = rawCode.endsWith('\n') ? rawCode.slice(0, -1) : rawCode

    if (language === 'mermaid') {
      return <MermaidBlock code={codeText} />
    }

    return (
      <div className="code-block markdown-code-block">
        <div className="code-block-header">
          <span className="code-block-lang">{language || 'code'}</span>
          <CopyButton value={codeText} label="Copy" />
        </div>
        <pre className="markdown-code-pre" tabIndex={0}>
          <code className={className}>{codeText}</code>
        </pre>
      </div>
    )
  }

  return <pre>{children}</pre>
}

const markdownComponents: Components = {
  a: ({ children, href }) => (
    <a href={href} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  ),
  img: ({ alt }) => <span className="muted">[Image: {alt || 'attachment'}]</span>,
  pre: MarkdownPre,
}

export default function Markdown({
  children,
  compact = false,
}: {
  children: string
  compact?: boolean
}) {
  const rootRef = useRef<HTMLDivElement>(null)

  // Make genuinely overflowing KaTeX display and inline equations keyboard-focusable
  // (WCAG 2.1.1 scrollable-region-focusable) without adding Tab stops to short formulas.
  useEffect(() => {
    const root = rootRef.current
    if (!root) return
    const syncScrollableTabIndex = () => {
      const candidates = root.querySelectorAll<HTMLElement>(
        '.katex-display, :not(.katex-display) > .katex',
      )
      for (const el of candidates) {
        if (el.scrollWidth > el.clientWidth + 1) {
          if (el.getAttribute('tabindex') !== '0') el.setAttribute('tabindex', '0')
        } else if (el.hasAttribute('tabindex')) {
          el.removeAttribute('tabindex')
        }
      }
    }
    syncScrollableTabIndex()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(syncScrollableTabIndex)
    observer.observe(root)
    return () => observer.disconnect()
  }, [children])

  return (
    <div ref={rootRef} className={`markdown ${compact ? 'markdown-compact' : ''}`}>
      <ReactMarkdown
        skipHtml
        remarkPlugins={remarkPlugins}
        rehypePlugins={rehypePlugins}
        components={markdownComponents}
      >
        {children}
      </ReactMarkdown>
    </div>
  )
}
