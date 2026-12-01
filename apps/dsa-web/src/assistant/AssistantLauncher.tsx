/** AI 助手宿主 — 全站常驻挂载点(在 App.tsx 的 Shell 内渲染一次)。

负责: 可拖动悬浮球 + 右缘抽屉、Ctrl/⌘+K 与 Esc、按当前路由上报页面上下文、
把 navigate_page 工具结果转成前端路由跳转。使用 portal 挂到 body, 不受页面布局裁剪。
*/
import { useEffect } from 'react'
import { createPortal } from 'react-dom'
import { useLocation, useNavigate } from 'react-router-dom'
import {
  closeAssistant, initAssistant, setPageContext, toggleAssistant, useAssistantStore,
} from './store'
import { FloatingButton } from './ui/FloatingButton'
import { AssistantDrawer } from './ui/Drawer'
import './assistant.css'

const PAGE_LABELS: Record<string, string> = {
  '/': '首页 / 自选股',
  '/dashboard': '分析看板',
  '/chat': 'AI 分析',
  '/portfolio': '持仓组合',
  '/decision-signals': '决策信号',
  '/screening': '智能选股',
  '/data': '数据中心',
  '/backtest': '策略回测',
  '/alerts': '告警中心',
  '/usage': 'Token 用量',
  '/settings': '系统设置',
  '/login': '登录页',
}

function resolveSymbol(search: string): string {
  try {
    const params = new URLSearchParams(search)
    for (const key of ['symbol', 'code', 'stock_code', 'stockCode', 'stock']) {
      const value = params.get(key)
      if (value && /^[A-Za-z0-9.]{4,16}$/.test(value)) return value
    }
  } catch { /* ignore */ }
  return ''
}

export function AssistantLauncher() {
  const location = useLocation()
  const navigate = useNavigate()
  const open = useAssistantStore(s => s.open)

  useEffect(() => { void initAssistant() }, [])

  useEffect(() => {
    setPageContext({
      page: PAGE_LABELS[location.pathname] ?? location.pathname,
      symbol: resolveSymbol(location.search),
    })
  }, [location.pathname, location.search])

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        toggleAssistant()
        return
      }
      if (event.key === 'Escape' && open) closeAssistant()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [open])

  useEffect(() => {
    const onNavigate = (event: Event) => {
      const path = (event as CustomEvent<string>).detail
      if (typeof path === 'string' && path.startsWith('/')) navigate(path)
    }
    window.addEventListener('dsa-assistant-navigate', onNavigate)
    return () => window.removeEventListener('dsa-assistant-navigate', onNavigate)
  }, [navigate])

  return createPortal(
    <div className="dsa-as-root">
      <FloatingButton />
      <AssistantDrawer />
    </div>,
    document.body,
  )
}
