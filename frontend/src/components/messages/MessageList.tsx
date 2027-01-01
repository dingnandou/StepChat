import clsx from 'clsx'
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useIsMobile } from '../../app/viewport.js'
import {
  buildMessageVersions,
  getVisibleMessages,
  type MessageVersions,
} from '../../services/chat/branches.js'
import { selectMessageVersion } from '../../services/chat/store.js'
import type { FileAttachment, Session, UserMessage as UserMessageType } from '../../services/chat/types.js'
import { IconChevronDownOutline14 } from '../base/icons.js'
import { AssistantMessage } from './AssistantMessage.js'
import { ConversationOutline, type OutlineItem } from './ConversationOutline.js'
import { ScrollToBottomContext } from './scrollContext.js'
import { UserMessage } from './UserMessage.js'
import styles from './MessageList.module.css'

const STICKY_THRESHOLD = 48
const EMPTY_VERSIONS: MessageVersions = { ids: [], index: -1 }

const buildOutlineTitle = (msg: UserMessageType, roundIndex: number): { title: string; fullTitle: string } => {
  const firstLine = msg.content
    .split(/\r?\n/)
    .map((line) => line.replace(/\s+/g, ' ').trim())
    .find(Boolean)
  if (firstLine) {
    return {
      title: firstLine.length > 48 ? `${firstLine.slice(0, 48)}…` : firstLine,
      fullTitle: firstLine.slice(0, 140),
    }
  }
  if (msg.files.length > 0) {
    const firstFile = msg.files[0].name.replace(/\.pdf$/i, '')
    const suffix = msg.files.length > 1 ? ` 等${msg.files.length}个文件` : ''
    const combined = `${firstFile}${suffix}`
    return {
      title: combined.length > 48 ? `${combined.slice(0, 48)}…` : combined,
      fullTitle: msg.files.map((f) => f.name).join('、'),
    }
  }
  const fallback = `第 ${roundIndex} 轮提问`
  return { title: fallback, fullTitle: fallback }
}

export const MessageList = ({
  session,
  streaming,
  footer,
}: {
  session: Session
  streaming: boolean
  footer: React.ReactNode
}) => {
  const isMobile = useIsMobile()
  const scrollRef = useRef<HTMLDivElement>(null)
  const contentRef = useRef<HTMLDivElement>(null)
  const stickyRef = useRef(true)
  const scrollTopRef = useRef(0)
  const restoreScrollRef = useRef<{ messageId: string; top: number } | null>(null)
  const [showJumpBottom, setShowJumpBottom] = useState(false)
  const [activeOutlineId, setActiveOutlineId] = useState<string | null>(null)
  const outlineRafRef = useRef<number | null>(null)

  const messages = useMemo(() => getVisibleMessages(session), [session])

  // 稳定引用：仅当文档附件列表真正变化时才产生新数组，彻底避免流式吐字触发所有历史消息重跑 Markdown + KaTeX
  const docFilesCacheRef = useRef<{ key: string; list: FileAttachment[] }>({ key: '', list: [] })
  const sessionDocFiles = useMemo(() => {
    const seen = new Set<string>()
    const list: FileAttachment[] = []
    for (const m of session.messages) {
      if (m.role === 'user' && m.files.length > 0) {
        for (const f of m.files) {
          if (!f.isImage && !seen.has(f.id)) {
            seen.add(f.id)
            list.push(f)
          }
        }
      }
    }
    const key = list.map((f) => `${f.id}:${f.name}:${f.pageCount}`).join('|')
    if (key === docFilesCacheRef.current.key) {
      return docFilesCacheRef.current.list
    }
    docFilesCacheRef.current = { key, list }
    return list
  }, [session.messages])

  // 稳定引用：仅当用户提问条目或标题变化时更新导览列表，流式回复期间保持引用不变
  const outlineCacheRef = useRef<{ key: string; list: OutlineItem[] }>({ key: '', list: [] })
  const outlineItems = useMemo<OutlineItem[]>(() => {
    const list: OutlineItem[] = []
    let round = 0
    for (const msg of messages) {
      if (msg.role === 'user') {
        round += 1
        const { title, fullTitle } = buildOutlineTitle(msg, round)
        list.push({ id: msg.id, title, fullTitle })
      }
    }
    const key = list.map((it) => `${it.id}:${it.title}`).join('\n')
    if (key === outlineCacheRef.current.key) {
      return outlineCacheRef.current.list
    }
    outlineCacheRef.current = { key, list }
    return list
  }, [messages])

  const outlineItemsRef = useRef<OutlineItem[]>(outlineItems)
  outlineItemsRef.current = outlineItems

  const [previousVersions, setPreviousVersions] = useState(() =>
    buildMessageVersions(session, new Map())
  )
  const versions = useMemo(
    () => buildMessageVersions(session, previousVersions),
    [session, previousVersions]
  )
  if (versions !== previousVersions) {
    setPreviousVersions(versions)
  }
  const lastMessageId = messages.at(-1)?.id

  const syncActiveOutline = useCallback(() => {
    const el = scrollRef.current
    const items = outlineItemsRef.current
    if (!el || items.length === 0) {
      setActiveOutlineId(null)
      return
    }
    const distToBottom = el.scrollHeight - el.scrollTop - el.clientHeight
    if (distToBottom < STICKY_THRESHOLD) {
      const lastId = items[items.length - 1].id
      setActiveOutlineId((prev) => (prev === lastId ? prev : lastId))
      return
    }
    const containerTop = el.getBoundingClientRect().top
    const anchorY = containerTop + 120
    const nodes = el.querySelectorAll<HTMLElement>('[data-outline-msg-id]')
    let current = items[0].id
    for (const node of nodes) {
      const id = node.dataset.outlineMsgId
      if (!id) continue
      if (node.getBoundingClientRect().top <= anchorY) {
        current = id
      } else {
        break
      }
    }
    setActiveOutlineId((prev) => (prev === current ? prev : current))
  }, [])

  const jumpToMessage = useCallback((messageId: string) => {
    const el = scrollRef.current
    if (!el) return
    const target = el.querySelector<HTMLElement>(
      `[data-outline-msg-id="${CSS.escape(messageId)}"]`
    )
    if (!target) return
    stickyRef.current = false
    setActiveOutlineId(messageId)
    const offset = target.getBoundingClientRect().top - el.getBoundingClientRect().top + el.scrollTop - 16
    el.scrollTo({ top: Math.max(0, offset), behavior: 'smooth' })
  }, [])

  const scrollToBottom = useCallback((force = false) => {
    const el = scrollRef.current
    if (el && (force || stickyRef.current)) {
      if (force) {
        stickyRef.current = true
        setShowJumpBottom(false)
      }
      el.scrollTop = el.scrollHeight
      scrollTopRef.current = el.scrollTop
    }
  }, [])

  // 稳定 Context 函数引用，避免每次流式渲染穿透所有 memoized Markdown 组件
  const scrollToBottomSilent = useCallback(() => scrollToBottom(false), [scrollToBottom])

  useLayoutEffect(() => {
    const content = contentRef.current
    const scroll = scrollRef.current
    if (!content || !scroll) return
    const observer = new ResizeObserver(() => scrollToBottom(false))
    observer.observe(content)
    observer.observe(scroll)
    return () => observer.disconnect()
  }, [isMobile, scrollToBottom])

  useLayoutEffect(() => {
    const anchor = restoreScrollRef.current
    const scroll = scrollRef.current
    if (anchor && scroll) {
      const switcher = scroll.querySelector<HTMLElement>(
        `[data-message-version="${CSS.escape(anchor.messageId)}"]`
      )
      if (switcher) {
        scroll.scrollTop += switcher.getBoundingClientRect().top - anchor.top
      }
      restoreScrollRef.current = null
      return
    }
    stickyRef.current = true
    setShowJumpBottom(false)
    scrollToBottom(true)
  }, [session.id, lastMessageId, scrollToBottom])

  // 仅当会话或导览列表条目变动时在下一帧异步同步一次高亮，绝不在渲染提交期同步回流
  useEffect(() => {
    const rafId = requestAnimationFrame(() => syncActiveOutline())
    return () => cancelAnimationFrame(rafId)
  }, [session.id, outlineItems, syncActiveOutline])

  const selectVersion = useCallback(
    (messageId: string, anchorTop: number) => {
      if (streaming) return
      restoreScrollRef.current = { messageId, top: anchorTop }
      stickyRef.current = false
      void selectMessageVersion(session.id, messageId)
    },
    [session.id, streaming]
  )

  useLayoutEffect(() => {
    const el = scrollRef.current
    if (!el) return
    if (stickyRef.current) {
      scrollToBottom(false)
    } else {
      el.scrollTop = scrollTopRef.current
    }
    const onScroll = () => {
      const dist = el.scrollHeight - el.scrollTop - el.clientHeight
      const nearBottom = dist < STICKY_THRESHOLD
      if (nearBottom) {
        stickyRef.current = true
        setShowJumpBottom((prev) => (prev ? false : prev))
      } else if (el.scrollTop < scrollTopRef.current) {
        stickyRef.current = false
        const shouldShow = dist > 140
        setShowJumpBottom((prev) => (prev === shouldShow ? prev : shouldShow))
      } else {
        const shouldShow = dist > 140
        setShowJumpBottom((prev) => (prev === shouldShow ? prev : shouldShow))
      }
      scrollTopRef.current = el.scrollTop
      if (outlineRafRef.current === null) {
        outlineRafRef.current = requestAnimationFrame(() => {
          outlineRafRef.current = null
          syncActiveOutline()
        })
      }
    }
    el.addEventListener('scroll', onScroll, { passive: true })
    return () => {
      el.removeEventListener('scroll', onScroll)
      if (outlineRafRef.current !== null) {
        cancelAnimationFrame(outlineRafRef.current)
        outlineRafRef.current = null
      }
    }
  }, [isMobile, scrollToBottom, syncActiveOutline])

  const lastIndex = messages.length - 1
  return (
    <ScrollToBottomContext.Provider value={scrollToBottomSilent}>
      <div className={styles.wrapper}>
        <div
          ref={isMobile ? undefined : scrollRef}
          className={clsx(styles.container, 'stepchat-msg-scroll')}
        >
          <div ref={isMobile ? scrollRef : undefined} className={styles.scroll}>
            <div ref={contentRef} className={clsx(styles.column, 'stepchat-msg-column')}>
              {messages.map((message, index) =>
                message.role === 'user' ? (
                  <UserMessage
                    key={message.id}
                    sessionId={session.id}
                    message={message}
                    isFirst={index === 0}
                    isLast={index === lastIndex || index === lastIndex - 1}
                    busy={streaming}
                    versions={versions.get(message.id) ?? EMPTY_VERSIONS}
                    onSelectVersion={selectVersion}
                  />
                ) : (
                  <AssistantMessage
                    key={message.id}
                    sessionId={session.id}
                    message={message}
                    isLast={index === lastIndex}
                    streaming={streaming && index === lastIndex}
                    busy={streaming}
                    docFiles={sessionDocFiles}
                    versions={versions.get(message.id) ?? EMPTY_VERSIONS}
                    onSelectVersion={selectVersion}
                  />
                )
              )}
            </div>
          </div>
          {showJumpBottom ? (
            <button
              type="button"
              className="stepchat-jump-bottom"
              onClick={() => scrollToBottom(true)}
              aria-label="回到底部"
              title="回到底部"
            >
              <IconChevronDownOutline14 />
            </button>
          ) : null}
          {footer}
        </div>
        {!isMobile && outlineItems.length >= 2 ? (
          <ConversationOutline
            items={outlineItems}
            activeId={activeOutlineId ?? outlineItems[outlineItems.length - 1]?.id ?? null}
            onJump={jumpToMessage}
          />
        ) : null}
      </div>
    </ScrollToBottomContext.Provider>
  )
}
