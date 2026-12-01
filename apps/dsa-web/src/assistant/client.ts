/** AI 助手自包含 HTTP 客户端 — NDJSON 流式解析 + 状态/会话查询。 */
import type {
  AssistantContext,
  AssistantEvent,
  AssistantSession,
  AssistantStatus,
  ChatHistoryMessage,
  QuickSuggest,
} from './types'

const BASE = '/api/v1/assistant'

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(BASE + path, init)
  if (!res.ok) throw new Error(`AI 助手接口请求失败: ${res.status}`)
  return res.json() as Promise<T>
}

export function fetchAssistantStatus(): Promise<AssistantStatus> {
  return requestJson<AssistantStatus>('/status')
}

export function fetchAssistantSuggests(): Promise<QuickSuggest[]> {
  return requestJson<{ suggests: QuickSuggest[] }>('/suggests').then(body => body.suggests)
}

export function fetchAssistantSessions(): Promise<{ sessions: AssistantSession[]; activeId: string }> {
  return requestJson<{ sessions: AssistantSession[]; activeId: string }>('/sessions')
}

export function saveAssistantSessions(sessions: AssistantSession[], activeId: string): Promise<unknown> {
  return requestJson<unknown>('/sessions', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ sessions, activeId }),
  })
}

export function decideAssistantAction(callId: string, approve: boolean): Promise<void> {
  return requestJson<unknown>(`/actions/${callId}/decision`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ approve }),
  }).then(() => undefined)
}

function parseEventLine(line: string): AssistantEvent | null {
  const text = line.trim()
  if (!text) return null
  try {
    return JSON.parse(text) as AssistantEvent
  } catch {
    return null
  }
}

/** 对话主入口: POST NDJSON, 逐行 yield 事件; signal 支持中断。 */
export async function* assistantChatStream(
  body: {
    messages: ChatHistoryMessage[]
    context?: AssistantContext
    autoApprove?: boolean
  },
  signal?: AbortSignal,
): AsyncGenerator<AssistantEvent> {
  const res = await fetch(BASE + '/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      messages: body.messages,
      context: body.context,
      autoApprove: body.autoApprove,
    }),
    signal,
  })
  if (!res.ok) {
    let detail = ''
    try {
      const parsed = JSON.parse(await res.text()) as { detail?: string; message?: string }
      detail = parsed.detail ?? parsed.message ?? ''
    } catch { /* 走状态码文案 */ }
    throw new Error(detail || `AI 助手请求失败: ${res.status}`)
  }
  if (!res.body) throw new Error('响应无 body')

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buf = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buf += decoder.decode(value, { stream: true })
    const lines = buf.split('\n')
    buf = lines.pop() ?? ''
    for (const line of lines) {
      const event = parseEventLine(line)
      if (event) yield event
    }
  }
  const tail = parseEventLine(buf)
  if (tail) yield tail
}
