/** 助手设置 — 免确认开关、悬浮球显隐、当前模型与工具覆盖概况。 */
import { setAutoApprove, setFabVisible, useAssistantStore } from '../store'

export function SettingsMenu({ onClose }: { onClose: () => void }) {
  const status = useAssistantStore(s => s.status)
  const autoApprove = useAssistantStore(s => s.autoApprove)
  const fabVisible = useAssistantStore(s => s.fabVisible)

  return (
    <div className="dsa-as-menu dsa-as-settings" onClick={event => event.stopPropagation()}>
      <div className="dsa-as-menu-sep" />
      <div className="dsa-as-settings-row">
        <div className="dsa-as-settings-label">
          <span>写操作免确认</span>
          <small>关闭后写操作会弹出确认卡</small>
        </div>
        <button
          type="button"
          className={`dsa-as-switch ${autoApprove ? 'on' : ''}`}
          onClick={() => setAutoApprove(!autoApprove)}
          aria-label="切换写操作免确认"
        />
      </div>
      <div className="dsa-as-settings-row">
        <div className="dsa-as-settings-label">
          <span>显示悬浮球</span>
          <small>仍可用 Ctrl/⌘ + K 打开</small>
        </div>
        <button
          type="button"
          className={`dsa-as-switch ${fabVisible ? 'on' : ''}`}
          onClick={() => setFabVisible(!fabVisible)}
          aria-label="切换悬浮球显示"
        />
      </div>
      <div className="dsa-as-menu-sep" />
      <div className="dsa-as-notice" style={{ padding: '2px 4px' }}>
        模型: {status?.model ?? '读取中'} · 原生工具 {status?.native_tools ?? '—'} 个 · 全站接口工具 {status?.extra_tools ?? '—'} 个
      </div>
      <div className="dsa-as-notice" style={{ padding: '2px 4px' }}>
        {status?.configured === false ? 'AI 未配置' : 'AI 已就绪'}
      </div>
      <div className="dsa-as-menu-sep" />
      <button type="button" className="dsa-as-menu-item" onClick={onClose}>关闭</button>
    </div>
  )
}
