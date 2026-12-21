import type { ReactNode } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'

/**
 * 消息渲染：由手写正则解析器换成 react-markdown + remark-gfm
 * （支持标准 GFM：表格、任务列表、删除线、围栏代码、链接等），
 * 保留原 md-code / md-table-wrap 样式类与安全外链属性。
 */
export default function MarkdownText({ text }: { text: string }) {
  return (
    <ReactMarkdown
      remarkPlugins={[remarkGfm]}
      components={{
        a: ({ children, href }) => (
          <a href={href} target="_blank" rel="noreferrer">
            {children}
          </a>
        ),
        table: ({ children }) => (
          <div className="md-table-wrap">
            <table>{children}</table>
          </div>
        ),
        pre: ({ children }) => {
          const code = children as React.ReactElement<{
            className?: string
            children?: ReactNode
          }> | undefined
          const language = /language-([\w+-]+)/.exec(code?.props?.className ?? '')?.[1] ?? ''
          return (
            <div className="md-code">
              {language && <div className="md-code-lang">{language}</div>}
              <pre>{code}</pre>
            </div>
          )
        },
      }}
    >
      {text}
    </ReactMarkdown>
  )
}
