/** 右缘滑入的非模态抽屉 — 会话列表、消息流、输入区与设置。 */
import type React from 'react'
import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import {
  ChevronDown, MessageSquarePlus, Send, Settings2, Square, Trash2, X,
} from 'lucide-react'
import {
  closeAssistant, decideAction, deleteSession, newSession, retryLast,
  selectSession, sendMessage, setAutoApprove, stopSending, useAssistantStore,
} from '../store'
import { AssistantMessageView, EmptyState, UserBubble } from './Messages'
import { SettingsMenu } from './SettingsMenu'

const WIDTH_KEY = 'dsa.assistant.width.v1'
const MIN_WIDTH = 420

function loadWidth(): number {
  try {
    const raw = Number(localStorage.getItem(WIDTH_KEY))
    if (raw >= MIN_WIDTH) return Math.min(raw, window.innerWidth - 64)
  } catch { /* ignore */ }
  return 640
}

export function AssistantDrawer() {
  const open = useAssistantStore(s => s.open)
  const sending = useAssistantStore(s => s.sending)
  const sessions = useAssistantStore(s => s.sessions)
  const activeId = useAssistantStore(s => s.activeId)
  const status = useAssistantStore(s => s.status)
  const suggests = useAssistantStore(s => s.suggests)
  const autoApprove = useAssistantStore(s => s.autoApprove)
  const [input, setInput] = useState('')
  const [width, setWidth] = useState(loadWidth)
  const [menu, setMenu] = useState<'sessions' | 'settings' | null>(null)
  const bodyRef = useRef<HTMLDivElement>(null)
  const resizing = useRef<{ startX: number; startWidth: number } | null>(null)

  useEffect(() => {
    const onMove = (event: PointerEvent) => {
      const state = resizing.current
      if (!state) return
      const next = Math.min(Math.max(MIN_WIDTH, state.startWidth + (state.startX - event.clientX)), window.innerWidth - 64)
      setWidth(next)
    }
    const onUp = () => {
      if (!resizing.current) return
      resizing.current = null
      try { localStorage.setItem(WIDTH_KEY, String(width)) } catch { /* ignore */ }
    }
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
    return () => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
    }
  }, [width])

  const active = sessions.find(s => s.id === activeId) ?? sessions[sessions.length - 1] ?? null
  const messages = active?.messages ?? []
  const lastLength = messages.length ? (messages[messages.length - 1].content?.length ?? 0) : 0

  useEffect(() => {
    const node = bodyRef.current
    if (node) node.scrollTop = node.scrollHeight
  }, [messages.length, lastLength, open])

  if (!open) return null

  const submit = (text?: string) => {
    const value = (text ?? input).trim()
    if (!value || sending) return
    setInput('')
    void sendMessage(value)
  }

  const onKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault()
      submit()
    }
  }

  return createPortal(
    <div className="dsa-as-root">
      <div className="dsa-as-backdrop" onClick={closeAssistant} />
      <aside className="dsa-as-drawer" style={{ width }} onClick={() => menu && setMenu(null)}>
        <div className="dsa-as-resizer" onPointerDown={event => {
          resizing.current = { startX: event.clientX, startWidth: width }
          event.preventDefault()
        }} />
        <header className="dsa-as-header">
          <div className="dsa-as-title">DSA AI 助手</div>
          <span className="dsa-as-badge">{status?.model ?? '加载中'}</span>
          <div className="dsa-as-spacer" />
          <div style={{ position: 'relative' }}>
            <button type="button" className="dsa-as-icon-btn" aria-label="会话历史" onClick={event => {
              event.stopPropagation(); setMenu(menu === 'sessions' ? null : 'sessions')
            }}>
              <ChevronDown size={17} />
            </button>
            {menu === 'sessions' && (
              <div className="dsa-as-menu" style={{ top: '100%', right: 0 }} onClick={e => e.stopPropagation()}>
                <button type="button" className="dsa-as-menu-item" onClick={() => { newSession(); setMenu(null) }}>
                  <MessageSquarePlus size={14} /> 新建对话
                </button>
                <div className="dsa-as-menu-sep" />
                {sessions.length === 0 && <div className="dsa-as-notice" style={{ padding: '4px 8px' }}>暂无历史会话</div>}
                {[...sessions].reverse().map(session => (
                  <div key={session.id} className="dsa-as-menu-item" style={{ gap: 4 }}>
                    <button type="button" style={{ flex: 1, background: 'none', border: 0, color: 'inherit', cursor: 'pointer', textAlign: 'left', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
                      onClick={() => { selectSession(session.id); setMenu(null) }}>
                      {session.id === activeId ? '● ' : ''}{session.title || '新对话'}
                    </button>
                    <button type="button" className="dsa-as-icon-btn" style={{ width: 22, height: 22 }} aria-label="删除会话"
                      onClick={() => deleteSession(session.id)}>
                      <Trash2 size={12} />
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>
          <button type="button" className="dsa-as-icon-btn" aria-label="新建对话" onClick={() => { newSession(); setMenu(null) }}>
            <MessageSquarePlus size={17} />
          </button>
          <div style={{ position: 'relative' }}>
            <button type="button" className="dsa-as-icon-btn" aria-label="助手设置" onClick={event => {
              event.stopPropagation(); setMenu(menu === 'settings' ? null : 'settings')
            }}>
              <Settings2 size={17} />
            </button>
            {menu === 'settings' && <SettingsMenu onClose={() => setMenu(null)} />}
          </div>
          <button type="button" className="dsa-as-icon-btn" aria-label="关闭 (Esc)" onClick={closeAssistant}>
            <X size={18} />
          </button>
        </header>

        <div className="dsa-as-body" ref={bodyRef}>
          {messages.length === 0
            ? <EmptyState status={status} suggests={suggests} onPick={prompt => submit(prompt)} />
            : messages.map(message => message.role === 'user'
              ? <UserBubble key={message.id} content={message.content} />
              : <AssistantMessageView key={message.id} message={message}
                  onDecide={(callId, approve) => void decideAction(callId, approve)} onRetry={retryLast} />)}
        </div>

        <footer className="dsa-as-footer">
          <div className="dsa-as-input-wrap">
            <textarea
              className="dsa-as-input"
              value={input}
              onChange={event => setInput(event.target.value)}
              onKeyDown={onKeyDown}
              placeholder="问行情、持仓、信号、告警或任意 DSA 功能… (Enter 发送, Shift+Enter 换行)"
              rows={2}
            />
            {sending
              ? <button type="button" className="dsa-as-send" aria-label="停止" onClick={stopSending}><Square size={16} /></button>
              : <button type="button" className="dsa-as-send" aria-label="发送" disabled={!input.trim()} onClick={() => submit()}><Send size={17} /></button>}
          </div>
          <div className="dsa-as-hint">
            Ctrl/⌘ + K 打开 · Esc 关闭 · 写操作{autoApprove ? '免确认直接执行' : '需确认'}
            <button type="button" style={{ background: 'none', border: 0, color: 'var(--as-accent)', cursor: 'pointer', marginLeft: 8 }}
              onClick={() => setAutoApprove(!autoApprove)}>切换</button>
          </div>
        </footer>
      </aside>
    </div>,
    document.body,
  )
}
