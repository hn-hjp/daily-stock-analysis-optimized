/** 可拖动悬浮球 — 位置持久化, 点击打开/关闭助手。 */
import type React from 'react'
import { useEffect, useRef, useState } from 'react'
import { Sparkles } from 'lucide-react'
import { toggleAssistant, useAssistantStore } from '../store'

const POS_KEY = 'dsa.assistant.fab.pos.v1'
const DEFAULT_POS = { x: 0, y: 0 } // 0 表示使用右下角默认值

interface Pos { x: number; y: number }

function loadPos(): Pos {
  try {
    const raw = localStorage.getItem(POS_KEY)
    if (!raw) return DEFAULT_POS
    const parsed = JSON.parse(raw) as Pos
    if (typeof parsed.x === 'number' && typeof parsed.y === 'number') return parsed
  } catch { /* ignore */ }
  return DEFAULT_POS
}

export function FloatingButton() {
  const fabVisible = useAssistantStore(s => s.fabVisible)
  const configured = useAssistantStore(s => s.status?.configured !== false)
  const [pos, setPos] = useState<Pos>(loadPos)
  const drag = useRef<{ startX: number; startY: number; originX: number; originY: number; moved: boolean } | null>(null)

  useEffect(() => {
    const clamp = () => {
      setPos(prev => {
        if (!prev.x && !prev.y) return prev
        return {
          x: Math.min(Math.max(0, prev.x), Math.max(0, window.innerWidth - 60)),
          y: Math.min(Math.max(0, prev.y), Math.max(0, window.innerHeight - 60)),
        }
      })
    }
    window.addEventListener('resize', clamp)
    return () => window.removeEventListener('resize', clamp)
  }, [])

  if (!fabVisible) return null

  const style: React.CSSProperties = pos.x || pos.y
    ? { left: pos.x, top: pos.y, right: 'auto', bottom: 'auto' }
    : { right: 24, bottom: 24 }

  const onPointerDown = (event: React.PointerEvent<HTMLButtonElement>) => {
    const rect = event.currentTarget.getBoundingClientRect()
    drag.current = {
      startX: event.clientX, startY: event.clientY,
      originX: rect.left, originY: rect.top, moved: false,
    }
    event.currentTarget.setPointerCapture(event.pointerId)
  }

  const onPointerMove = (event: React.PointerEvent<HTMLButtonElement>) => {
    const state = drag.current
    if (!state) return
    const dx = event.clientX - state.startX
    const dy = event.clientY - state.startY
    if (!state.moved && Math.abs(dx) + Math.abs(dy) < 4) return
    state.moved = true
    setPos({
      x: Math.min(Math.max(0, state.originX + dx), window.innerWidth - 60),
      y: Math.min(Math.max(0, state.originY + dy), window.innerHeight - 60),
    })
  }

  const onPointerUp = (event: React.PointerEvent<HTMLButtonElement>) => {
    const state = drag.current
    drag.current = null
    try { event.currentTarget.releasePointerCapture(event.pointerId) } catch { /* ignore */ }
    if (!state) return
    if (state.moved) {
      try { localStorage.setItem(POS_KEY, JSON.stringify(pos)) } catch { /* ignore */ }
    } else {
      toggleAssistant()
    }
  }

  return (
    <button
      type="button"
      className="dsa-as-fab"
      style={style}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      title="AI 助手 (Ctrl/⌘ + K)"
      aria-label="打开 AI 助手"
    >
      <Sparkles size={23} />
      {configured && <span className="dsa-as-fab-dot" />}
    </button>
  )
}
