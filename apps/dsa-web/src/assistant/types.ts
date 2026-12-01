/** AI 助手 NDJSON 事件与状态类型(协议与后端 src/assistant 一致)。 */

export interface AssistantStatus {
  configured: boolean
  provider: string
  model: string
  supports_tools: boolean
  auto_approve: boolean
  native_tools: number
  extra_tools: number
}

export interface QuickSuggest {
  id: string
  label: string
  prompt: string
  group?: string
}

export type AssistantEvent =
  | { type: 'notice'; message: string }
  | { type: 'tool_call'; call_id: string; name: string; args: Record<string, unknown> }
  | { type: 'tool_result'; call_id: string; name: string; ok: boolean; summary: string; elapsed_ms: number; navigate?: string }
  | { type: 'action_confirm'; call_id: string; name: string; label: string; risk: string; expires_in: number }
  | { type: 'rounds_confirm'; call_id: string; reached: number; expires_in: number }
  | { type: 'delta'; content: string }
  | { type: 'assistant_context'; reasoning_content: string; reasoning_context: string }
  | { type: 'error'; kind: string; message: string; hint?: string }
  | { type: 'done' }
  | { type: 'ping' }

export interface ChatHistoryMessage {
  role: 'user' | 'assistant'
  content: string
  reasoning_content?: string
  reasoning_context?: string
}

export interface AssistantContext {
  page?: string
  symbol?: string
}

export type ToolCallStatus = 'running' | 'awaiting' | 'approved' | 'denied' | 'ok' | 'error'

export interface ToolCallConfirm {
  label: string
  risk: string
  expiresIn: number
  kind: 'action' | 'rounds'
  reached?: number
}

export interface ToolCallRecord {
  callId: string
  name: string
  args: Record<string, unknown>
  status: ToolCallStatus
  summary?: string
  elapsedMs?: number
  confirm?: ToolCallConfirm
}

export type AssistantError = { kind: string; message: string; hint?: string }

export type ChatMessage =
  | { id: string; role: 'user'; content: string }
  | {
      id: string
      role: 'assistant'
      content: string
      reasoningContent?: string
      reasoningContext?: string
      toolCalls: ToolCallRecord[]
      notices: string[]
      error?: AssistantError
    }

export interface AssistantSession {
  id: string
  title: string
  createdAt: number
  messages: ChatMessage[]
}
