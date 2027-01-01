import { memo, useCallback, useEffect, useRef, useState, type MouseEvent as ReactMouseEvent } from 'react'
import type { MarkdownBlock, MarkdownPage, MarkdownRun } from '../../services/backend.js'
import {
  extractSyncAnchors,
  scoreAnchorMatch,
  type PdfLocateRequest,
} from '../../services/pdfSync.js'
import {
  cleanSelectedText,
  SelectionTranslatePopover,
  type SelectionTarget,
} from './SelectionTranslatePopover.js'

const renderHighlightedText = (text: string, query: string) => {
  const q = query.trim()
  if (!q) return text
  const lower = text.toLowerCase()
  const qLower = q.toLowerCase()
  const out: React.ReactNode[] = []
  let pos = 0
  let key = 0
  while (true) {
    const idx = lower.indexOf(qLower, pos)
    if (idx === -1) break
    if (idx > pos) out.push(text.slice(pos, idx))
    out.push(
      <mark key={key++} className="stepchat-md-search-hit">
        {text.slice(idx, idx + q.length)}
      </mark>
    )
    pos = idx + q.length
  }
  if (pos === 0) return text
  if (pos < text.length) out.push(text.slice(pos))
  return out
}

const renderRuns = (runs: MarkdownRun[], searchQuery: string) =>
  runs.map((run, idx) => {
    const content = renderHighlightedText(run.text, searchQuery)
    if (run.link) {
      return (
        <a
          key={idx}
          href={run.link}
          target="_blank"
          rel="noopener noreferrer"
          className="stepchat-md-link"
        >
          {content}
        </a>
      )
    }
    if (run.sup) {
      return (
        <sup key={idx} className="stepchat-md-sup">
          {content}
        </sup>
      )
    }
    if (run.sub) {
      return (
        <sub key={idx} className="stepchat-md-sub">
          {content}
        </sub>
      )
    }
    if (run.bold && run.italic) {
      return (
        <strong key={idx}>
          <em>{content}</em>
        </strong>
      )
    }
    if (run.bold) {
      return <strong key={idx}>{content}</strong>
    }
    if (run.italic) {
      return <em key={idx}>{content}</em>
    }
    return <span key={idx}>{content}</span>
  })

const MarkdownBlockView = memo(function MarkdownBlockView({
  block,
  blockIdx,
  searchQuery,
}: {
  block: MarkdownBlock
  blockIdx: number
  searchQuery: string
}) {
  const children = renderRuns(block.runs, searchQuery)
  if (block.type === 'heading') {
    const level = block.level ?? 2
    if (level === 1) {
      return (
        <h1 className="stepchat-md-h1" data-md-block-idx={blockIdx}>
          {children}
        </h1>
      )
    }
    if (level === 2) {
      return (
        <h2 className="stepchat-md-h2" data-md-block-idx={blockIdx}>
          {children}
        </h2>
      )
    }
    return (
      <h3 className="stepchat-md-h3" data-md-block-idx={blockIdx}>
        {children}
      </h3>
    )
  }
  if (block.type === 'caption') {
    return (
      <div className="stepchat-md-caption" data-md-block-idx={blockIdx}>
        {children}
      </div>
    )
  }
  if (block.type === 'list_item') {
    return (
      <div className="stepchat-md-list-item" data-md-block-idx={blockIdx}>
        {children}
      </div>
    )
  }
  return (
    <p className="stepchat-md-p" data-md-block-idx={blockIdx}>
      {children}
    </p>
  )
})

const MarkdownPageSection = memo(function MarkdownPageSection({
  page,
  showPageDivider,
  searchQuery,
}: {
  page: MarkdownPage
  showPageDivider: boolean
  searchQuery: string
}) {
  return (
    <section className="stepchat-md-page" data-md-page={page.pageNum}>
      {showPageDivider ? (
        <div className="stepchat-md-page-divider" aria-hidden="true">
          <span>第 {page.pageNum} 页</span>
        </div>
      ) : null}
      {page.blocks.length === 0 ? (
        <div className="stepchat-md-empty-page">
          第 {page.pageNum} 页未提取到可排版文本（可能为纯图页，可切换至「PDF 原文」或点右上角发给模型识图）。
        </div>
      ) : (
        page.blocks.map((blk, idx) => (
          <MarkdownBlockView
            key={idx}
            block={blk}
            blockIdx={idx}
            searchQuery={searchQuery}
          />
        ))
      )}
    </section>
  )
})

/**
 * 书生·端砚同款「Markdown」精排连续阅读器：
 * - 整篇论文连续滚读，清晰大标题、自然段与右上角上标引用；
 * - 原生 HTML 文本，鼠标双击或拖选单词 100% 精准绝不带出周围多余词；
 * - 共用极速 `[ 翻译 | 问 AI | 复制 ]` 划词浮窗、滚动页码实时同步、页内搜索高亮与双向双击联动。
 */
export const PdfMarkdownViewer = ({
  attachmentId,
  docName,
  pages,
  loading,
  fontSize = 15,
  jumpRequest,
  locateRequest,
  searchQuery = '',
  onCurrentPageChange,
  onFontSizeChange,
  onAskSelection,
  onDoubleClickToSync,
}: {
  attachmentId: string
  docName: string
  pages: MarkdownPage[]
  loading: boolean
  fontSize?: number
  jumpRequest: { page: number; seq: number } | null
  locateRequest: PdfLocateRequest | null
  searchQuery?: string
  onCurrentPageChange: (page: number) => void
  onFontSizeChange?: (nextSize: number) => void
  onAskSelection: (payload: { text: string; pageNum: number; context: string }) => void
  onDoubleClickToSync: (payload: {
    pageNum: number
    clickedText: string
    contextText: string
    yRatio: number
  }) => void
}) => {
  const scrollRef = useRef<HTMLDivElement>(null)
  const [selectionTarget, setSelectionTarget] = useState<SelectionTarget | null>(null)
  const visiblePageRef = useRef(1)
  const programmaticUntilRef = useRef(0)
  const highlightedElRef = useRef<HTMLElement | null>(null)
  const highlightTimerRef = useRef<number | null>(null)

  const clearSelectionPopover = useCallback(() => {
    setSelectionTarget(null)
  }, [])

  const flashBlock = useCallback((el: HTMLElement) => {
    if (highlightedElRef.current && highlightedElRef.current !== el) {
      highlightedElRef.current.classList.remove('stepchat-md-sync-highlight')
    }
    if (highlightTimerRef.current !== null) {
      window.clearTimeout(highlightTimerRef.current)
    }
    el.classList.remove('stepchat-md-sync-highlight')
    void el.offsetWidth
    el.classList.add('stepchat-md-sync-highlight')
    highlightedElRef.current = el
    highlightTimerRef.current = window.setTimeout(() => {
      el.classList.remove('stepchat-md-sync-highlight')
      if (highlightedElRef.current === el) highlightedElRef.current = null
      highlightTimerRef.current = null
    }, 2600)
  }, [])

  useEffect(() => {
    return () => {
      if (highlightTimerRef.current !== null) {
        window.clearTimeout(highlightTimerRef.current)
      }
    }
  }, [])

  const scrollToPage = useCallback((targetPage: number, smooth = false) => {
    const container = scrollRef.current
    if (!container) return
    const sec = container.querySelector<HTMLElement>(`.stepchat-md-page[data-md-page="${targetPage}"]`)
    if (!sec) return
    programmaticUntilRef.current = performance.now() + 500
    visiblePageRef.current = targetPage
    const offset = sec.getBoundingClientRect().top - container.getBoundingClientRect().top + container.scrollTop - 12
    container.scrollTo({ top: Math.max(0, offset), behavior: smooth ? 'smooth' : 'auto' })
  }, [])

  // 响应外部跳页请求（顶部页码框 / 左侧引用角标 / 搜索命中）
  useEffect(() => {
    if (!jumpRequest || pages.length === 0) return
    const id = requestAnimationFrame(() => scrollToPage(jumpRequest.page, false))
    return () => cancelAnimationFrame(id)
  }, [jumpRequest, pages.length, scrollToPage])

  // 响应来自左侧译文双击的精准段落定位高亮
  useEffect(() => {
    if (!locateRequest || locateRequest.fileId !== attachmentId || pages.length === 0) return
    const container = scrollRef.current
    if (!container) return
    const sec = container.querySelector<HTMLElement>(
      `.stepchat-md-page[data-md-page="${locateRequest.pageNum}"]`
    )
    if (!sec) return

    const blocks = Array.from(sec.querySelectorAll<HTMLElement>('[data-md-block-idx]'))
    if (blocks.length === 0) {
      scrollToPage(locateRequest.pageNum, true)
      return
    }
    let bestEl = blocks[0]
    let bestScore = -1
    blocks.forEach((el, idx) => {
      const aScore = scoreAnchorMatch(locateRequest.anchors, extractSyncAnchors(el.textContent || ''))
      const ratio = blocks.length > 1 ? idx / (blocks.length - 1) : 0.5
      const posBonus = (1 - Math.abs(ratio - locateRequest.relativeIndex)) * 2.5
      const total = aScore + posBonus
      if (total > bestScore) {
        bestScore = total
        bestEl = el
      }
    })
    programmaticUntilRef.current = performance.now() + 520
    visiblePageRef.current = locateRequest.pageNum
    const cRect = container.getBoundingClientRect()
    const bRect = bestEl.getBoundingClientRect()
    const idealTop = bRect.top - cRect.top + container.scrollTop - Math.max(56, cRect.height * 0.28)
    container.scrollTo({ top: Math.max(0, idealTop), behavior: 'smooth' })
    flashBlock(bestEl)
  }, [locateRequest, attachmentId, pages.length, scrollToPage, flashBlock])

  // 滚动实时同步当前页
  useEffect(() => {
    const container = scrollRef.current
    if (!container || pages.length === 0) return
    let rafId: number | null = null

    const detect = () => {
      rafId = null
      const secs = container.querySelectorAll<HTMLElement>('.stepchat-md-page')
      if (secs.length === 0) return
      const cRect = container.getBoundingClientRect()
      const focusY = cRect.top + Math.min(160, cRect.height * 0.28)
      let bestPage = visiblePageRef.current
      let bestDist = Infinity
      for (const sec of secs) {
        const r = sec.getBoundingClientRect()
        const pNum = Number(sec.dataset.mdPage || '1')
        if (r.top <= focusY && r.bottom >= focusY) {
          bestPage = pNum
          bestDist = 0
          break
        }
        const dist = Math.min(Math.abs(r.top - focusY), Math.abs(r.bottom - focusY))
        if (dist < bestDist) {
          bestDist = dist
          bestPage = pNum
        }
      }
      if (bestPage !== visiblePageRef.current) {
        visiblePageRef.current = bestPage
        if (performance.now() >= programmaticUntilRef.current) {
          onCurrentPageChange(bestPage)
        }
      }
    }

    const onScroll = () => {
      if (rafId === null) rafId = requestAnimationFrame(detect)
    }
    container.addEventListener('scroll', onScroll, { passive: true })
    return () => {
      container.removeEventListener('scroll', onScroll)
      if (rafId !== null) cancelAnimationFrame(rafId)
    }
  }, [pages.length, onCurrentPageChange])

  // 支持 Ctrl + 滚轮直接缩放 Markdown 正文字号
  useEffect(() => {
    const container = scrollRef.current
    if (!container || !onFontSizeChange) return
    const onWheel = (e: WheelEvent) => {
      if (!e.ctrlKey) return
      e.preventDefault()
      onFontSizeChange(fontSize + (e.deltaY < 0 ? 1 : -1))
    }
    container.addEventListener('wheel', onWheel, { passive: false })
    return () => container.removeEventListener('wheel', onWheel)
  }, [fontSize, onFontSizeChange])

  // 原生 HTML 划词检测：精准提取所选词与所在句子的语境上下文
  const handleMouseUp = useCallback((e: ReactMouseEvent<HTMLDivElement>) => {
    if ((e.target as HTMLElement | null)?.closest('.stepchat-pdf-popover')) return
    requestAnimationFrame(() => {
      const sel = window.getSelection()
      if (!sel || sel.isCollapsed || sel.rangeCount === 0) {
        setSelectionTarget(null)
        return
      }
      const range = sel.getRangeAt(0)
      const anchorEl =
        range.commonAncestorContainer instanceof HTMLElement
          ? range.commonAncestorContainer
          : range.commonAncestorContainer.parentElement
      const articleEl = scrollRef.current?.querySelector('.stepchat-md-article')
      if (!anchorEl || !articleEl || !articleEl.contains(anchorEl)) return

      const cleaned = cleanSelectedText(sel.toString())
      if (cleaned.length < 2 || cleaned.length > 1500) return

      const pageEl = anchorEl.closest<HTMLElement>('.stepchat-md-page')
      const pageNum = Number(pageEl?.dataset.mdPage || visiblePageRef.current)
      const blockEl = anchorEl.closest<HTMLElement>('[data-md-block-idx]')
      const fullBlockText = (blockEl?.textContent || cleaned).replace(/\s+/g, ' ').trim()

      // 从整段里裁出紧邻选中词的一小段原句语境，既精准又省 Token
      let context = fullBlockText
      if (fullBlockText.length > 320) {
        const idx = fullBlockText.toLowerCase().indexOf(cleaned.toLowerCase())
        if (idx >= 0) {
          const start = Math.max(0, idx - 120)
          const end = Math.min(fullBlockText.length, idx + cleaned.length + 180)
          context = fullBlockText.slice(start, end)
        } else {
          context = fullBlockText.slice(0, 320)
        }
      }

      const rect = range.getBoundingClientRect()
      if (rect.width <= 0 && rect.height <= 0) return

      const centerX = rect.left + rect.width / 2
      const showBelow = rect.top < 110
      const y = showBelow ? rect.bottom + 8 : rect.top - 8

      setSelectionTarget({
        text: cleaned,
        context,
        pageNum,
        x: centerX,
        y,
        below: showBelow,
      })
    })
  }, [])

  // 双击右侧 Markdown 段落：右 -> 左精准跳到左侧对应中文译文（不阻碍原生双击选词弹翻译气泡）
  const handleDoubleClick = useCallback(
    (e: ReactMouseEvent<HTMLDivElement>) => {
      const target = e.target as HTMLElement | null
      if (!target || target.closest('a, button')) return
      const pageEl = target.closest<HTMLElement>('.stepchat-md-page')
      if (!pageEl) return
      const pageNum = Number(pageEl.dataset.mdPage || visiblePageRef.current)
      const pageRect = pageEl.getBoundingClientRect()
      const yRatio =
        pageRect.height > 0
          ? Math.max(0, Math.min(1, (e.clientY - pageRect.top) / pageRect.height))
          : 0.5
      const blockEl = target.closest<HTMLElement>('[data-md-block-idx]')
      const selText = cleanSelectedText(window.getSelection()?.toString() || '')
      const contextText = (blockEl?.textContent || selText).replace(/\s+/g, ' ').trim().slice(0, 500)
      onDoubleClickToSync({
        pageNum,
        clickedText: selText || contextText.slice(0, 80),
        contextText,
        yRatio,
      })
    },
    [onDoubleClickToSync]
  )

  if (loading && pages.length === 0) {
    return (
      <div className="stepchat-pdf-state">
        <div>正在生成精排 Markdown 阅读视图…</div>
      </div>
    )
  }

  return (
    <div ref={scrollRef} className="stepchat-md-scroll" onMouseUp={handleMouseUp}>
      <article
        className="stepchat-md-article"
        style={{ '--md-font-size': `${fontSize}px` } as React.CSSProperties}
        onDoubleClick={handleDoubleClick}
      >
        {pages.map((pg, idx) => (
          <MarkdownPageSection
            key={pg.pageNum}
            page={pg}
            showPageDivider={idx > 0}
            searchQuery={searchQuery}
          />
        ))}
      </article>

      <SelectionTranslatePopover
        attachmentId={attachmentId}
        docName={docName}
        target={selectionTarget}
        onClose={clearSelectionPopover}
        onAskSelection={onAskSelection}
      />
    </div>
  )
}
