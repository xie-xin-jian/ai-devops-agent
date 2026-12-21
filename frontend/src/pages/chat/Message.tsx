import MarkdownText from '../../components/MarkdownText'

export function AssistantText({ text, streaming }: { text: string; streaming?: boolean }) {
  return (
    <div className="markdown-body mb-7 break-words text-[14.5px] leading-[1.72] text-text-primary">
      <MarkdownText text={text} />
      {streaming && (
        <span className="ml-1 inline-block h-[14px] w-[7px] animate-pulse rounded-sm bg-text-primary align-[-2px]" />
      )}
    </div>
  )
}

export function AgentResponseDivider() {
  return (
    <div className="my-7 flex items-center gap-3 text-[11px] text-text-tertiary">
      <span className="h-px flex-1 bg-border-primary" />
      <span>Agent 继续回复</span>
      <span className="h-px flex-1 bg-border-primary" />
    </div>
  )
}

export function UserBubble({ text }: { text: string }) {
  return (
    <div className="mb-7 flex justify-end">
      <div className="max-w-[82%] whitespace-pre-wrap break-words rounded-[20px] bg-bg-tertiary px-4 py-2.5 text-[14px] leading-[1.65] text-text-primary">
        {text}
      </div>
    </div>
  )
}
