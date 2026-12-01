/** 助手正文 Markdown 渲染 — 支持 GFM 表格, 按 A 股习惯红涨绿跌着色。 */
import React from 'react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import type { Components } from 'react-markdown'

const PERCENT_RE = /([+-]\d+(?:\.\d+)?%|涨停|跌停)/g

function colorize(children: React.ReactNode): React.ReactNode {
  return React.Children.map(children, child => {
    if (typeof child !== 'string') return child
    const parts = child.split(PERCENT_RE)
    if (parts.length === 1) return child
    return parts.map((part, index) => {
      if (!part) return null
      if (/^[+-]\d/.test(part)) {
        return (
          <span key={index} className={part.startsWith('+') ? 'dsa-as-up' : 'dsa-as-down'}>
            {part}
          </span>
        )
      }
      if (part === '涨停') return <span key={index} className="dsa-as-up">{part}</span>
      if (part === '跌停') return <span key={index} className="dsa-as-down">{part}</span>
      return part
    })
  })
}

const components: Components = {
  p: ({ children, ...rest }) => <p {...rest}>{colorize(children)}</p>,
  li: ({ children, ...rest }) => <li {...rest}>{colorize(children)}</li>,
  td: ({ children, ...rest }) => <td {...rest}>{colorize(children)}</td>,
  th: ({ children, ...rest }) => <th {...rest}>{colorize(children)}</th>,
  strong: ({ children, ...rest }) => <strong {...rest}>{colorize(children)}</strong>,
  h1: ({ children, ...rest }) => <h1 {...rest}>{colorize(children)}</h1>,
  h2: ({ children, ...rest }) => <h2 {...rest}>{colorize(children)}</h2>,
  h3: ({ children, ...rest }) => <h3 {...rest}>{colorize(children)}</h3>,
  a: ({ children, ...rest }) => <a {...rest} target="_blank" rel="noreferrer">{children}</a>,
}

export const AssistantMarkdown = React.memo(function AssistantMarkdown({ content }: { content: string }) {
  if (!content) return null
  return (
    <div className="dsa-as-markdown">
      <Markdown remarkPlugins={[remarkGfm]} components={components}>{content}</Markdown>
    </div>
  )
})
