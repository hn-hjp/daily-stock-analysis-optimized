/** 消息渲染 — 用户气泡、正文、工具足迹卡、确认卡、错误与空状态快捷指令。 */
import React, { useState } from 'react'
import {
  AlertCircle, Check, ChevronDown, ChevronRight, Clock3, Loader2,
  Sparkles, Wrench, X,
} from 'lucide-react'
import { AssistantMarkdown } from '../markdown'
import type { AssistantStatus, ChatMessage, QuickSuggest, ToolCallRecord } from '../types'

const TOOL_LABELS: Record<string, string> = {
  dsa_api_catalog: '查询接口目录',
  dsa_api: '调用 DSA 接口',
  list_dsa_pages: '列出页面',
  navigate_page: '页面导航',
  get_realtime_quote: '实时行情',
  get_daily_history: '日线历史',
  get_analysis_context: '分析上下文',
  analyze_trend: '趋势分析',
  get_portfolio_snapshot: '组合快照',
  get_market_indices: '市场指数',
}

const ERROR_TITLES: Record<string, string> = {
  no_key: '尚未配置 AI 模型',
  input_too_long: '输入过长',
  network: '网络或超时错误',
  model: '模型返回异常',
  timeout: '请求超时',
}

function toolLabel(name: string): string {
  return TOOL_LABELS[name] ?? name
}

const STATUS_ICON: Record<ToolCallRecord['status'], React.ReactNode> = {
  running: <Loader2 size={13} className="dsa-as-spin" />,
  awaiting: <Clock3 size={13} />,
  approved: <Check size={13} />,
  denied: <X size={13} />,
  ok: <Check size={13} />,
  error: <X size={13} />,
}

function ConfirmCard({ call, onDecide }: {
  call: ToolCallRecord
  onDecide: (callId: string, approve: boolean) => void
}) {
  if (!call.confirm || call.status !== 'awaiting') return null
  return (
    <div className="dsa-as-confirm">
      <div className="dsa-as-confirm-title">{call.confirm.label}</div>
      <div className="dsa-as-confirm-risk">{call.confirm.risk}</div>
      <div className="dsa-as-confirm-actions">
        <button type="button" className="dsa-as-btn dsa-as-btn-primary" onClick={() => onDecide(call.callId, true)}>
          确认执行
        </button>
        <button type="button" className="dsa-as-btn" onClick={() => onDecide(call.callId, false)}>
          拒绝
        </button>
      </div>
    </div>
  )
}

function FootprintCard({ calls, onDecide }: {
  calls: ToolCallRecord[]
  onDecide: (callId: string, approve: boolean) => void
}) {
  const [expanded, setExpanded] = useState(true)
  if (!calls.length) return null
  const running = calls.some(c => c.status === 'running')
  const failed = calls.some(c => c.status === 'error' || c.status === 'denied')
  return (
    <div className="dsa-as-footprint">
      <button type="button" className="dsa-as-footprint-head dsa-as-menu-item" onClick={() => setExpanded(v => !v)}>
        {expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
        <Wrench size={13} />
        <span>工具调用记录 · {calls.length}</span>
        {running && <Loader2 size={12} className="dsa-as-spin" />}
        {failed && <AlertCircle size={12} className="dsa-as-tool-err" />}
      </button>
      {expanded && calls.map(call => (
        <React.Fragment key={call.callId}>
          <div className="dsa-as-tool-row">
            <span className={`dsa-as-tool-name ${call.status === 'error' || call.status === 'denied' ? 'dsa-as-tool-err' : ''}`}>
              {STATUS_ICON[call.status]} {toolLabel(call.name)}
            </span>
            <span className="dsa-as-tool-summary">{call.summary ?? (call.status === 'running' ? '执行中…' : '')}</span>
            {call.elapsedMs !== undefined && <span className="dsa-as-tool-ms">{call.elapsedMs}ms</span>}
          </div>
          <ConfirmCard call={call} onDecide={onDecide} />
        </React.Fragment>
      ))}
    </div>
  )
}

function ErrorBubble({ error, onRetry }: {
  error: NonNullable<Extract<ChatMessage, { role: 'assistant' }>['error']>
  onRetry?: () => void
}) {
  return (
    <div className="dsa-as-error">
      <div className="dsa-as-error-title">{ERROR_TITLES[error.kind] ?? '发生错误'}</div>
      <div>{error.message}</div>
      {error.hint && <div className="dsa-as-notice">建议: {error.hint}</div>}
      {onRetry && <button type="button" className="dsa-as-btn" style={{ marginTop: 8 }} onClick={onRetry}>重试</button>}
    </div>
  )
}

export function UserBubble({ content }: { content: string }) {
  return (
    <div className="dsa-as-msg dsa-as-msg-user">
      <div className="dsa-as-user-bubble">{content}</div>
    </div>
  )
}

export function AssistantMessageView({ message, onDecide, onRetry }: {
  message: Extract<ChatMessage, { role: 'assistant' }>
  onDecide: (callId: string, approve: boolean) => void
  onRetry?: () => void
}) {
  const waiting = !message.content && !message.toolCalls.length && !message.error
  return (
    <div className="dsa-as-msg dsa-as-assistant">
      {message.notices.map((notice, index) => <div key={index} className="dsa-as-notice">{notice}</div>)}
      {waiting && <div className="dsa-as-thinking"><i /><i /><i />&nbsp;思考中</div>}
      <FootprintCard calls={message.toolCalls} onDecide={onDecide} />
      {message.content && <AssistantMarkdown content={message.content} />}
      {message.error && <ErrorBubble error={message.error} onRetry={onRetry} />}
    </div>
  )
}

export function EmptyState({ status, suggests, onPick }: {
  status: AssistantStatus | null
  suggests: QuickSuggest[]
  onPick: (prompt: string) => void
}) {
  if (status && !status.configured) {
    return (
      <div className="dsa-as-empty">
        <div className="dsa-as-empty-title">AI 助手</div>
        <div className="dsa-as-unconfigured">
          AI 模型尚未配置。请在 DSA 的 .env 中设置 LLM 凭据(如 LLM_MINIMAX_API_KEY)后重启服务。
        </div>
      </div>
    )
  }
  const groups: Array<{ name: string; items: QuickSuggest[] }> = []
  for (const item of suggests) {
    const name = item.group ?? '更多'
    let group = groups.find(g => g.name === name)
    if (!group) { group = { name, items: [] }; groups.push(group) }
    group.items.push(item)
  }
  return (
    <div className="dsa-as-empty">
      <div className="dsa-as-empty-title"><Sparkles size={15} style={{ verticalAlign: -2, marginRight: 6 }} />DSA AI 助手</div>
      <div className="dsa-as-empty-sub">
        在任意页面问我行情、持仓、信号、告警或数据问题; 我会调用 DSA 的真实接口作答, 工具调用记录可展开核对。
      </div>
      {groups.map(group => (
        <div key={group.name} className="dsa-as-suggest-group">
          <div className="dsa-as-suggest-group-title">{group.name}</div>
          <div className="dsa-as-suggest-grid">
            {group.items.map(item => (
              <button key={item.id} type="button" className="dsa-as-suggest" onClick={() => onPick(item.prompt)}>
                {item.label}
              </button>
            ))}
          </div>
        </div>
      ))}
    </div>
  )
}
