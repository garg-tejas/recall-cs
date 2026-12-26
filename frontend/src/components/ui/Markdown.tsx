import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'

import { cx } from './cx'

/**
 * Model and textbook text. Raw HTML stays inert, and images are dropped so that
 * generated text cannot make the browser call out to another site.
 */
export default function Markdown({ children, className }: { children: string; className?: string }) {
  return (
    <div className={cx('markdown', className)}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        disallowedElements={['img']}
        components={{
          a: ({ node: _node, ...props }) => <a {...props} target="_blank" rel="noreferrer noopener" />,
        }}
      >
        {children}
      </ReactMarkdown>
    </div>
  )
}
