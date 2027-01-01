import clsx from 'clsx'
import { memo, useEffect, useRef, useState } from 'react'

export type OutlineItem = {
  id: string
  title: string
  fullTitle: string
}

/**
 * DeepSeek 风格右侧悬浮「对话轮次小标题导览」：
 * - 平时仅在聊天区右缘显示一列极简短横线，零遮挡；
 * - 鼠标悬停丝滑展开白色圆角浮窗卡片，右对齐展示每轮提问标题与指示线；
 * - 当前视口所在轮次以品牌蓝高亮，点击任意条目平滑跳转至对应上下文。
 */
export const ConversationOutline = memo(function ConversationOutline({
  items,
  activeId,
  onJump,
}: {
  items: OutlineItem[]
  activeId: string | null
  onJump: (messageId: string) => void
}) {
  const [expanded, setExpanded] = useState(false)
  const hideTimerRef = useRef<number | null>(null)
  const activeBtnRef = useRef<HTMLButtonElement | null>(null)

  const clearHideTimer = () => {
    if (hideTimerRef.current !== null) {
      window.clearTimeout(hideTimerRef.current)
      hideTimerRef.current = null
    }
  }

  const handleEnter = () => {
    clearHideTimer()
    setExpanded(true)
  }

  const handleLeave = () => {
    clearHideTimer()
    hideTimerRef.current = window.setTimeout(() => {
      setExpanded(false)
    }, 120)
  }

  useEffect(() => clearHideTimer, [])

  useEffect(() => {
    if (expanded && activeBtnRef.current) {
      activeBtnRef.current.scrollIntoView({ block: 'nearest' })
    }
  }, [expanded, activeId])

  if (items.length < 2) return null

  return (
    <nav
      className={clsx('stepchat-outline-root', expanded && 'expanded')}
      aria-label="当前对话上下文导览"
      onMouseEnter={handleEnter}
      onMouseLeave={handleLeave}
    >
      {/* 默认收起态：极简短横线时间轴 */}
      <div className="stepchat-outline-rail" aria-hidden={expanded}>
        {items.map((item) => {
          const isActive = item.id === activeId
          return (
            <button
              key={item.id}
              type="button"
              className={clsx('stepchat-outline-tick-btn', isActive && 'active')}
              onClick={() => onJump(item.id)}
              title={item.fullTitle}
              tabIndex={-1}
            >
              <span className="stepchat-outline-tick" />
            </button>
          )
        })}
      </div>

      {/* 悬停展开态：白色圆角小标题浮窗卡片 */}
      {expanded ? (
        <div className="stepchat-outline-popover" role="list">
          {items.map((item) => {
            const isActive = item.id === activeId
            return (
              <button
                key={item.id}
                ref={isActive ? activeBtnRef : undefined}
                type="button"
                role="listitem"
                className={clsx('stepchat-outline-row', isActive && 'active')}
                title={item.fullTitle}
                onClick={() => onJump(item.id)}
              >
                <span className="stepchat-outline-label">{item.title}</span>
                <span className="stepchat-outline-dash" />
              </button>
            )
          })}
        </div>
      ) : null}
    </nav>
  )
})
