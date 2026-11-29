import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'

export default function Markdown({
  children,
  compact = false,
}: {
  children: string
  compact?: boolean
}) {
  return (
    <div className={`markdown ${compact ? 'markdown-compact' : ''}`}>
      <ReactMarkdown
        skipHtml
        remarkPlugins={[remarkGfm]}
        components={{
          a: ({ children, href }) => (
            <a href={href} target="_blank" rel="noopener noreferrer">
              {children}
            </a>
          ),
          img: ({ alt }) => <span className="muted">[Image: {alt || 'attachment'}]</span>,
        }}
      >
        {children}
      </ReactMarkdown>
    </div>
  )
}
