import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import {
  ArrowUp,
  Folder,
  Plus,
  Plug,
  Square,
  Trash2,
} from 'lucide-react'
import { useAppStore } from '../store/useAppStore'
import { ApprovalPanel } from './chat/ApprovalPanel'
import { AgentResponseDivider, AssistantText, UserBubble } from './chat/Message'
import { ToolActivity } from './chat/ToolActivity'

export default function Chat() {
  const { messages, isStreaming, toolHistory, liveText, currentStatus } = useAppStore()
  const scrollRef = useRef<HTMLDivElement>(null)
  const empty = messages.length === 0 && !isStreaming

  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight
    }
  }, [messages, isStreaming, liveText, toolHistory])

  return (
    <div className="flex h-full flex-col bg-bg-primary">
      <div ref={scrollRef} className="min-h-0 flex-1 overflow-y-auto">
        {empty ? (
          <div className="mx-auto flex h-full w-full max-w-[780px] flex-col justify-center px-6 pb-24">
            <div className="mb-2 text-center text-[11px] font-medium uppercase tracking-[0.18em] text-text-tertiary">
              DevOps workspace
            </div>
            <h1 className="mb-9 text-center text-[30px] font-normal tracking-[-0.025em] text-text-primary">
              有什么可以帮你？
            </h1>
            <Composer />
          </div>
        ) : (
          <div className="mx-auto w-full max-w-[780px] px-7 pb-10 pt-12">
            {messages.map((message, index) => {
              const isUser = message.role === 'user'
              const previous = messages[index - 1]
              const startsNewAssistantTurn =
                !isUser && previous?.role === 'assistant'
              const withTools =
                !isStreaming
                && message.role === 'assistant'
                && index === messages.length - 1
                && toolHistory.length > 0
              return (
                <div key={`${message.role}-${index}`}>
                  {startsNewAssistantTurn && <AgentResponseDivider />}
                  {withTools && <ToolActivity records={toolHistory} />}
                  {isUser ? (
                    <UserBubble text={message.content} />
                  ) : (
                    <AssistantText text={message.content} />
                  )}
                </div>
              )
            })}

            {isStreaming && (
              <div>
                {toolHistory.length > 0 && (
                  <ToolActivity records={toolHistory} streaming />
                )}
                {liveText ? (
                  <AssistantText text={liveText} streaming />
                ) : toolHistory.length === 0 ? (
                  <div className="mb-4 flex items-center gap-2 text-[13px] text-text-tertiary">
                    <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-text-tertiary" />
                    {currentStatus || 'thinking'}
                  </div>
                ) : null}
              </div>
            )}
          </div>
        )}
      </div>

      {!empty && (
        <div className="shrink-0 bg-gradient-to-t from-bg-primary via-bg-primary to-transparent pb-5 pt-7">
          <div className="mx-auto w-full max-w-[780px] px-6">
            <Composer />
            {isStreaming && currentStatus && (
              <div className="mt-1.5 text-center text-[11px] text-text-tertiary">
                {currentStatus}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}

function Composer() {
  const {
    sendMessage,
    stopStreaming,
    isStreaming,
    targets,
    activeTargetId,
    activateTarget,
    setView,
    resetMessages,
    pendingActions,
    pendingActionBusyId,
    confirmPendingAction,
    cancelPendingAction,
  } = useAppStore()
  const [input, setInput] = useState('')
  const [pickerOpen, setPickerOpen] = useState(false)
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const activeTarget = targets.find((target) => target.id === activeTargetId)

  useEffect(() => {
    const element = textareaRef.current
    if (!element) return
    element.style.height = 'auto'
    element.style.height = `${Math.min(element.scrollHeight, 200)}px`
  }, [input])

  const submit = () => {
    if (!input.trim() || isStreaming) return
    sendMessage(input)
    setInput('')
  }

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault()
      submit()
    }
  }

  return (
    <div className="relative">
      {pendingActions.length > 0 && (
        <ApprovalPanel
          actions={pendingActions}
          busyId={pendingActionBusyId}
          onConfirm={confirmPendingAction}
          onCancel={cancelPendingAction}
        />
      )}

      <div className="codex-composer rounded-[28px] border border-border-primary bg-bg-primary transition-colors">
        <textarea
          ref={textareaRef}
          rows={1}
          value={input}
          onChange={(event) => setInput(event.target.value)}
          onKeyDown={handleKeyDown}
          disabled={isStreaming}
          placeholder={isStreaming ? 'agent 正在执行…' : '给 agent 分配一个任务'}
          className="max-h-[200px] w-full resize-none bg-transparent px-5 pb-1 pt-4 text-[14px] leading-[1.6] text-text-primary placeholder:text-text-tertiary focus:outline-none disabled:opacity-60"
        />
        <div className="flex items-end justify-between gap-2 px-2.5 pb-2.5 pt-1">
          <div className="flex min-w-0 items-center gap-0.5">
            <button
              onClick={() => setPickerOpen((value) => !value)}
              className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-text-secondary transition-colors hover:bg-bg-tertiary hover:text-text-primary"
              title="选择运维项目"
            >
              <Plus size={17} />
            </button>
            <button
              onClick={() => setPickerOpen((value) => !value)}
              className="flex min-w-0 items-center gap-1.5 rounded-full px-2 py-1.5 text-[12px] text-text-secondary transition-colors hover:bg-bg-tertiary hover:text-text-primary"
            >
              <Folder size={13} />
              <span className="max-w-[150px] truncate">
                {activeTarget ? activeTarget.name : '选择项目'}
              </span>
            </button>
            <button
              onClick={() => setView('skills')}
              className="hidden items-center gap-1.5 rounded-full px-2 py-1.5 text-[12px] text-text-secondary transition-colors hover:bg-bg-tertiary hover:text-text-primary sm:flex"
            >
              <Plug size={13} />
              Plugins
            </button>
          </div>
          <div className="flex shrink-0 items-center gap-1.5">
            <button
              onClick={resetMessages}
              className="flex h-7 w-7 items-center justify-center rounded-full text-text-tertiary transition-colors hover:bg-bg-tertiary hover:text-text-primary"
              title="清空对话"
            >
              <Trash2 size={13} />
            </button>
            <span className="hidden text-[11px] text-text-tertiary sm:inline">
              devops-agent
            </span>
            <button
              onClick={isStreaming ? stopStreaming : submit}
              disabled={!isStreaming && !input.trim()}
              className="flex h-8 w-8 items-center justify-center rounded-full bg-text-primary text-bg-primary transition-opacity hover:opacity-85 disabled:opacity-30"
              title={isStreaming ? '停止' : '发送'}
            >
              {isStreaming ? <Square size={12} fill="currentColor" /> : <ArrowUp size={16} />}
            </button>
          </div>
        </div>
      </div>

      {pickerOpen && (
        <>
          <div className="fixed inset-0 z-10" onClick={() => setPickerOpen(false)} />
          <div className="absolute bottom-full left-0 z-20 mb-2 max-h-72 w-[340px] overflow-y-auto rounded-xl border border-border-primary bg-bg-primary py-1 shadow-[0_12px_40px_rgba(35,31,25,0.14)]">
            <div className="px-3 pb-1 pt-2 text-[10px] uppercase tracking-[0.12em] text-text-tertiary">
              选择项目
            </div>
            {targets.length === 0 && (
              <div className="px-3 py-2 text-[12px] text-text-tertiary">还没有运维项目</div>
            )}
            {targets.map((target) => {
              const selected = target.id === activeTargetId
              return (
                <button
                  key={target.id}
                  onClick={() => {
                    activateTarget(target.id)
                    setPickerOpen(false)
                  }}
                  className={`flex w-full items-center gap-2 px-3 py-2 text-left transition-colors hover:bg-bg-tertiary ${
                    selected ? 'text-text-primary' : 'text-text-secondary'
                  }`}
                >
                  <Folder size={14} className="shrink-0 text-text-tertiary" />
                  <span className="min-w-0 flex-1 truncate text-[13px]">{target.name}</span>
                  <span className="max-w-[120px] shrink-0 truncate text-[10px] text-text-tertiary">
                    {target.root}
                  </span>
                </button>
              )
            })}
            <div className="mt-1 border-t border-border-secondary pt-1">
              <button
                onClick={() => {
                  setPickerOpen(false)
                  setView('targets')
                }}
                className="flex w-full items-center gap-2 px-3 py-2 text-left text-[12px] text-text-tertiary transition-colors hover:bg-bg-tertiary hover:text-text-primary"
              >
                <Plus size={12} />
                管理运维项目
              </button>
            </div>
          </div>
        </>
      )}
    </div>
  )
}
