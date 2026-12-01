/** AI 助手状态 — 会话/消息/工具足迹/设置, 服务端持久化 + localStorage 兜底。 */
import { create } from 'zustand'
import {
  assistantChatStream,
  decideAssistantAction,
  fetchAssistantSessions,
  fetchAssistantStatus,
  fetchAssistantSuggests,
  saveAssistantSessions,
} from './client'
import type {
  AssistantContext,
  AssistantEvent,
  AssistantSession,
  AssistantStatus,
  ChatHistoryMessage,
  ChatMessage,
  QuickSuggest,
  ToolCallRecord,
} from './types'

const STORAGE_KEY = 'dsa.assistant.sessions.v1'
const FAB_KEY = 'dsa.assistant.fab.enabled'
const APPROVE_KEY = 'dsa.assistant.autoApprove'
const MAX_SESSIONS = 20
const MAX_MESSAGES = 200
const MAX_INPUT_CHARS = 4000
const SERVER_SYNC_DEBOUNCE_MS = 1500

function readBool(key: string, fallback: boolean): boolean {
  try {
    const raw = localStorage.getItem(key)
    return raw === null ? fallback : raw === 'true'
  } catch { return fallback }
}

function loadLocal(): { sessions: AssistantSession[]; activeId: string } {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return { sessions: [], activeId: '' }
    const parsed = JSON.parse(raw) as { sessions?: AssistantSession[]; activeId?: string }
    return {
      sessions: Array.isArray(parsed.sessions) ? parsed.sessions.slice(-MAX_SESSIONS) : [],
      activeId: typeof parsed.activeId === 'string' ? parsed.activeId : '',
    }
  } catch { return { sessions: [], activeId: '' } }
}

const local = loadLocal()

export interface AssistantState {
  sessions: AssistantSession[]
  activeId: string
  open: boolean
  sending: boolean
  fabVisible: boolean
  autoApprove: boolean
  pageContext: AssistantContext
  status: AssistantStatus | null
  suggests: QuickSuggest[]
  initialized: boolean
}

export const useAssistantStore = create<AssistantState>(() => ({
  sessions: local.sessions,
  activeId: local.activeId,
  open: false,
  sending: false,
  fabVisible: readBool(FAB_KEY, true),
  autoApprove: readBool(APPROVE_KEY, true),
  pageContext: {},
  status: null,
  suggests: [],
  initialized: false,
}))

let syncTimer: ReturnType<typeof setTimeout> | null = null
let abortController: AbortController | null = null

function uid(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 9)}`
}

function activeSession(): AssistantSession | null {
  const { sessions, activeId } = useAssistantStore.getState()
  return sessions.find(s => s.id === activeId) ?? sessions[0] ?? null
}

function persistLocal(): void {
  const { sessions, activeId } = useAssistantStore.getState()
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ sessions, activeId }))
  } catch { /* localStorage 不可用时不阻断 */ }
}

function scheduleServerSync(): void {
  if (syncTimer) clearTimeout(syncTimer)
  syncTimer = setTimeout(() => {
    syncTimer = null
    const { sessions, activeId } = useAssistantStore.getState()
    void saveAssistantSessions(sessions, activeId).catch(() => undefined)
  }, SERVER_SYNC_DEBOUNCE_MS)
}

function commit(updater: (sessions: AssistantSession[], activeId: string) => { sessions: AssistantSession[]; activeId?: string }): void {
  const state = useAssistantStore.getState()
  const next = updater(state.sessions, state.activeId)
  const trimmed = next.sessions
    .slice(-MAX_SESSIONS)
    .map(s => ({ ...s, messages: s.messages.slice(-MAX_MESSAGES) }))
  useAssistantStore.setState({ sessions: trimmed, activeId: next.activeId ?? state.activeId })
  persistLocal()
  scheduleServerSync()
}

function ensureSession(): AssistantSession {
  let session = activeSession()
  if (session) return session
  const created: AssistantSession = { id: uid(), title: '新对话', createdAt: Date.now(), messages: [] }
  commit(() => ({ sessions: [created], activeId: created.id }))
  return created
}

function patchAssistant(
  sessionId: string,
  assistantId: string,
  patch: (message: Extract<ChatMessage, { role: 'assistant' }>) => Extract<ChatMessage, { role: 'assistant' }>,
): void {
  commit((sessions, activeId) => ({
    sessions: sessions.map(s => s.id !== sessionId ? s : {
      ...s,
      messages: s.messages.map(m => m.id === assistantId && m.role === 'assistant' ? patch(m) : m),
    }),
    activeId,
  }))
}

function buildHistory(messages: ChatMessage[]): ChatHistoryMessage[] {
  const out: ChatHistoryMessage[] = []
  for (const m of messages) {
    if (m.role === 'user' && m.content.trim()) {
      out.push({ role: 'user', content: m.content })
    } else if (m.role === 'assistant' && m.content.trim()) {
      const item: ChatHistoryMessage = { role: 'assistant', content: m.content }
      if (m.reasoningContent) {
        item.reasoning_content = m.reasoningContent
        item.reasoning_context = m.reasoningContext
      }
      out.push(item)
    }
  }
  return out
}

interface TurnCursor { sessionId: string; assistantId: string }

function applyEvent(event: AssistantEvent, cursor: TurnCursor): void {
  if (event.type === 'ping') return
  if (event.type === 'done') {
    useAssistantStore.setState({ sending: false })
    return
  }
  patchAssistant(cursor.sessionId, cursor.assistantId, message => {
    switch (event.type) {
      case 'delta':
        return { ...message, content: message.content + event.content }
      case 'notice':
        return { ...message, notices: [...message.notices, event.message] }
      case 'assistant_context':
        return {
          ...message,
          reasoningContent: event.reasoning_content,
          reasoningContext: event.reasoning_context,
        }
      case 'error':
        return { ...message, error: { kind: event.kind, message: event.message, hint: event.hint } }
      case 'tool_call': {
        const record: ToolCallRecord = {
          callId: event.call_id, name: event.name, args: event.args, status: 'running',
        }
        return { ...message, toolCalls: [...message.toolCalls, record] }
      }
      case 'tool_result': {
        const calls = message.toolCalls.map(c => c.callId === event.call_id ? {
          ...c,
          status: (event.ok ? 'ok' : 'error') as ToolCallRecord['status'],
          summary: event.summary,
          elapsedMs: event.elapsed_ms,
        } : c)
        if (event.navigate) {
          window.dispatchEvent(new CustomEvent('dsa-assistant-navigate', { detail: event.navigate }))
        }
        return { ...message, toolCalls: calls }
      }
      case 'action_confirm': {
        const calls = message.toolCalls.map(c => c.callId === event.call_id ? {
          ...c, status: 'awaiting' as const,
          confirm: { label: event.label, risk: event.risk, expiresIn: event.expires_in, kind: 'action' as const },
        } : c)
        return { ...message, toolCalls: calls }
      }
      case 'rounds_confirm': {
        const calls = message.toolCalls.map(c => c.callId === event.call_id ? {
          ...c, status: 'awaiting' as const,
          confirm: {
            label: '继续工具调用', risk: `已完成 ${event.reached} 轮工具调用`,
            expiresIn: event.expires_in, kind: 'rounds' as const, reached: event.reached,
          },
        } : c)
        return { ...message, toolCalls: calls }
      }
      default:
        return message
    }
  })
}

export async function initAssistant(): Promise<void> {
  if (useAssistantStore.getState().initialized) return
  useAssistantStore.setState({ initialized: true })
  void fetchAssistantStatus().then(status => useAssistantStore.setState({ status })).catch(() => undefined)
  void fetchAssistantSuggests().then(suggests => useAssistantStore.setState({ suggests })).catch(() => undefined)
  try {
    const remote = await fetchAssistantSessions()
    if (Array.isArray(remote.sessions) && remote.sessions.length) {
      const state = useAssistantStore.getState()
      const merged = remote.sessions.map(s => ({
        ...s,
        messages: Array.isArray(s.messages) ? s.messages.slice(-MAX_MESSAGES) : [],
      }))
      useAssistantStore.setState({ sessions: merged.slice(-MAX_SESSIONS), activeId: remote.activeId || merged[0]?.id || state.activeId })
      persistLocal()
    }
  } catch { /* 服务端不可用时沿用 localStorage */ }
}

export async function sendMessage(textRaw: string): Promise<void> {
  const text = textRaw.trim().slice(0, MAX_INPUT_CHARS)
  if (!text || useAssistantStore.getState().sending) return
  const session = ensureSession()
  const userMessage: ChatMessage = { id: uid(), role: 'user', content: text }
  const assistantMessage: Extract<ChatMessage, { role: 'assistant' }> = {
    id: uid(), role: 'assistant', content: '', toolCalls: [], notices: [],
  }
  const title = session.messages.length === 0 ? text.slice(0, 24) : session.title
  commit((sessions, activeId) => ({
    sessions: sessions.map(s => s.id !== session.id ? s : {
      ...s, title, messages: [...s.messages, userMessage, assistantMessage],
    }),
    activeId,
  }))
  const history = buildHistory([...session.messages, userMessage])
  const cursor: TurnCursor = { sessionId: session.id, assistantId: assistantMessage.id }
  const state = useAssistantStore.getState()
  abortController = new AbortController()
  useAssistantStore.setState({ sending: true })
  try {
    for await (const event of assistantChatStream(
      { messages: history, context: state.pageContext, autoApprove: state.autoApprove },
      abortController.signal,
    )) {
      applyEvent(event, cursor)
    }
  } catch (error) {
    applyEvent({
      type: 'error', kind: 'network',
      message: error instanceof Error ? error.message : '对话请求失败',
    }, cursor)
  } finally {
    abortController = null
    useAssistantStore.setState({ sending: false })
    scheduleServerSync()
  }
}

export function stopSending(): void {
  abortController?.abort()
  abortController = null
  useAssistantStore.setState({ sending: false })
}

export function retryLast(): void {
  const session = activeSession()
  if (!session || useAssistantStore.getState().sending) return
  const lastUser = [...session.messages].reverse().find(m => m.role === 'user')
  if (!lastUser) return
  const index = session.messages.findIndex(m => m.id === lastUser.id)
  commit((sessions, activeId) => ({
    sessions: sessions.map(s => s.id !== session.id ? s : { ...s, messages: s.messages.slice(0, index) }),
    activeId,
  }))
  void sendMessage(lastUser.content)
}

export function openAssistant(): void { useAssistantStore.setState({ open: true }) }
export function closeAssistant(): void { useAssistantStore.setState({ open: false }) }
export function toggleAssistant(): void { useAssistantStore.setState(s => ({ open: !s.open })) }

export function newSession(): void {
  const created: AssistantSession = { id: uid(), title: '新对话', createdAt: Date.now(), messages: [] }
  commit(sessions => ({ sessions: [...sessions, created], activeId: created.id }))
}

export function selectSession(id: string): void {
  useAssistantStore.setState({ activeId: id })
  persistLocal()
  scheduleServerSync()
}

export function deleteSession(id: string): void {
  commit((sessions, activeId) => {
    const rest = sessions.filter(s => s.id !== id)
    return { sessions: rest, activeId: activeId === id ? (rest[rest.length - 1]?.id ?? '') : activeId }
  })
}

export function setFabVisible(visible: boolean): void {
  try { localStorage.setItem(FAB_KEY, String(visible)) } catch { /* ignore */ }
  useAssistantStore.setState({ fabVisible: visible })
}

export function setAutoApprove(enabled: boolean): void {
  try { localStorage.setItem(APPROVE_KEY, String(enabled)) } catch { /* ignore */ }
  useAssistantStore.setState({ autoApprove: enabled })
}

export function setPageContext(context: AssistantContext): void {
  useAssistantStore.setState({ pageContext: context })
}

export async function decideAction(callId: string, approve: boolean): Promise<void> {
  try {
    await decideAssistantAction(callId, approve)
    const session = activeSession()
    if (!session) return
    commit((sessions, activeId) => ({
      sessions: sessions.map(s => ({
        ...s,
        messages: s.messages.map(m => m.role !== 'assistant' ? m : {
          ...m,
          toolCalls: m.toolCalls.map(c => c.callId === callId ? {
            ...c, status: (approve ? 'approved' : 'denied') as ToolCallRecord['status'],
          } : c),
        }),
      })),
      activeId,
    }))
  } catch (error) {
    const session = activeSession()
    if (!session) return
    const message = error instanceof Error ? error.message : '确认请求失败'
    commit((sessions, activeId) => ({
      sessions: sessions.map(s => ({
        ...s,
        messages: s.messages.map(m => m.role !== 'assistant' ? m : {
          ...m,
          toolCalls: m.toolCalls.map(c => c.callId === callId ? {
            ...c, status: 'error' as const, summary: message,
          } : c),
        }),
      })),
      activeId,
    }))
  }
}

export function currentSession(): AssistantSession | null {
  return activeSession()
}
