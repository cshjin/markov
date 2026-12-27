import { isValidElement, useMemo } from 'react'
import type { ReactNode } from 'react'
import 'katex/dist/katex.min.css'
import type { Components, Options } from 'react-markdown'
import ReactMarkdown from 'react-markdown'
import rehypeKatex from 'rehype-katex'
import remarkGfm from 'remark-gfm'
import remarkMath from 'remark-math'
import { CopyButton } from './components'
import MermaidBlock from './MermaidBlock'
import { prepareScientificMarkdown } from './scientificMarkdown'

const remarkPlugins: NonNullable<Options['remarkPlugins']> = [remarkGfm, remarkMath]

interface HastNode {
  type?: string
  properties?: Record<string, unknown>
  children?: HastNode[]
}

function rehypeFocusableDisplayMath() {
  const walk = (node: HastNode) => {
    if (node.type === 'element' && node.properties) {
      const classes = node.properties.className
      if (Array.isArray(classes) && classes.includes('katex-display')) {
        node.properties.tabIndex = 0
      }
    }
    if (Array.isArray(node.children)) {
      for (const child of node.children) walk(child)
    }
  }
  return (tree: HastNode) => {
    walk(tree)
  }
}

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
  rehypeFocusableDisplayMath,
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
  const normalized = useMemo(() => prepareScientificMarkdown(children), [children])
  return (
    <div className={`markdown ${compact ? 'markdown-compact' : ''}`}>
      <ReactMarkdown
        skipHtml
        remarkPlugins={remarkPlugins}
        rehypePlugins={rehypePlugins}
        components={markdownComponents}
      >
        {normalized}
      </ReactMarkdown>
    </div>
  )
}
