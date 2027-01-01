import clsx from 'clsx'
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type MouseEvent as ReactMouseEvent,
} from 'react'
import { create } from 'zustand'
import { useIsMobile } from '../../app/viewport.js'
import { backendApi, type BackendAttachment, type MarkdownPage } from '../../services/backend.js'
import { getFileContentUrl } from '../../services/attachments.js'
import { appendDraftText, attachExistingToDraft } from '../../services/chat/drafts.js'
import { useChatStore } from '../../services/chat/store.js'
import {
  guessBestPageFromParsedPages,
  jumpFromPdfToTranslation,
  type PdfLocateRequest,
} from '../../services/pdfSync.js'
import { setSiderCollapsed } from '../../services/settings.js'
import { Button } from '../base/Button.js'
import { IconCloseOutline16, IconRightUpOutline14 } from '../base/icons.js'
import { IconButton } from '../base/IconButton.js'
import { showToast } from '../base/toastState.js'
import { PdfJsViewer } from './PdfJsViewer.js'
import { PdfMarkdownViewer } from './PdfMarkdownViewer.js'

const ZOTERO_STORAGE_KEY_RE = /[/\\]storage[/\\]([A-Z0-9]{8})[/\\]/i
const MD_FONT_STORAGE_KEY = 'stepchat_md_font_size'
const DEFAULT_MD_FONT_SIZE = 15

const loadSavedMdFontSize = (): number => {
  if (typeof window === 'undefined') return DEFAULT_MD_FONT_SIZE
  try {
    const raw = Number(window.localStorage.getItem(MD_FONT_STORAGE_KEY))
    if (Number.isFinite(raw) && raw >= 12 && raw <= 22) return Math.round(raw)
  } catch {
    // ignore
  }
  return DEFAULT_MD_FONT_SIZE
}

const resolveZoteroKey = (att: BackendAttachment | null): string | null => {
  if (!att) return null
  if (att.zoteroMeta?.attachmentKey) return att.zoteroMeta.attachmentKey
  if (att.externalPath) {
    const m = att.externalPath.match(ZOTERO_STORAGE_KEY_RE)
    if (m) return m[1].toUpperCase()
  }
  return null
}

/** 解析单页或页码范围输入（如 "5"、"3-5"、"2,4"），自动过滤越界并限制单次最多 4 页。 */
const parsePageSpec = (raw: string, totalPages: number, fallbackPage: number): number[] => {
  const cleaned = raw.trim()
  if (!cleaned) return [fallbackPage]
  const out: number[] = []
  const seen = new Set<number>()
  const pushPage = (p: number) => {
    const clamped = Math.max(1, Math.min(totalPages, p))
    if (!seen.has(clamped) && out.length < 4) {
      seen.add(clamped)
      out.push(clamped)
    }
  }
  for (const part of cleaned.split(/[,，、\s]+/)) {
    if (!part) continue
    const range = part.match(/^(\d+)[-–—~](\d+)$/)
    if (range) {
      const a = Math.max(1, Math.min(totalPages, Number(range[1])))
      const b = Math.max(1, Math.min(totalPages, Number(range[2])))
      const step = a <= b ? 1 : -1
      for (let p = a; step > 0 ? p <= b : p >= b; p += step) {
        pushPage(p)
        if (out.length >= 4) break
      }
      continue
    }
    if (/^\d+$/.test(part)) {
      pushPage(Number(part))
    }
  }
  return out.length > 0 ? out : [fallbackPage]
}

const isMultiPageSpec = (raw: string): boolean => /[-–—~,，、\s]/.test(raw.trim())

const formatPagesLabel = (pagesList: number[]): string => {
  if (pagesList.length === 1) return `第 ${pagesList[0]} 页`
  const sorted = [...pagesList].sort((a, b) => a - b)
  const contiguous = sorted.every((p, idx) => idx === 0 || p === sorted[idx - 1] + 1)
  if (contiguous) return `第 ${sorted[0]}-${sorted[sorted.length - 1]} 页`
  return `第 ${sorted.join(',')} 页`
}

type PreviewState = {
  attachment: BackendAttachment | null
  initialPage: number
  currentPage: number
  openSeq: number
  locateRequest: PdfLocateRequest | null
  open: (attachment: BackendAttachment, page?: number) => void
  setCurrentPage: (page: number) => void
  locateFromLeft: (req: Omit<PdfLocateRequest, 'seq'>) => void
  close: () => void
}

export const useFilePreview = create<PreviewState>((set) => ({
  attachment: null,
  initialPage: 1,
  currentPage: 1,
  openSeq: 0,
  locateRequest: null,
  open: (attachment, page = 1) => {
    const safePage = Math.max(1, page)
    set((s) => ({
      attachment,
      initialPage: safePage,
      currentPage: safePage,
      openSeq: s.openSeq + 1,
      locateRequest: null,
    }))
  },
  setCurrentPage: (page) => set({ currentPage: Math.max(1, page) }),
  locateFromLeft: (req) =>
    set((s) => ({
      locateRequest: { ...req, seq: (s.locateRequest?.seq ?? 0) + 1 },
    })),
  close: () => set({ attachment: null, initialPage: 1, currentPage: 1, locateRequest: null }),
}))

type ViewMode = 'native' | 'text' | 'figures'

const SearchIcon = () => (
  <svg width="13" height="13" viewBox="0 0 16 16" fill="none" aria-hidden="true">
    <circle cx="7.2" cy="7.2" r="4.8" stroke="currentColor" strokeWidth="1.5" />
    <path d="M10.9 10.9L14 14" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
  </svg>
)

/**
 * 右侧分屏论文与附件阅读侧边栏：
 * - PDF 使用内置 PDF.js 矢量阅读器（Web Worker + 视口懒渲染），滚动实时同步当前页与「发第 X 页给模型」；
 * - 支持类 Overleaf 双向双击中英段落定位高亮、划词语境速译与一键带入左侧追问；
 * - 辅助提供「文本」与「插图」视图、PDF 跨页搜索及一键 Zotero 7 直达当前页。
 */
export const FilePreviewModal = () => {
  const isMobile = useIsMobile()
  const attachment = useFilePreview((s) => s.attachment)
  const initialPage = useFilePreview((s) => s.initialPage)
  const openSeq = useFilePreview((s) => s.openSeq)
  const storeLocateRequest = useFilePreview((s) => s.locateRequest)
  const setStoreCurrentPage = useFilePreview((s) => s.setCurrentPage)
  const close = useFilePreview((s) => s.close)
  const activeId = useChatStore((s) => s.activeId)

  const [currentAtt, setCurrentAtt] = useState<BackendAttachment | null>(null)
  const [pageNum, setPageNum] = useState(1)
  const [pageInput, setPageInput] = useState('1')
  const [pdfNumPages, setPdfNumPages] = useState(0)
  const [jumpRequest, setJumpRequest] = useState<{ page: number; seq: number } | null>(null)
  const [resolvedLocate, setResolvedLocate] = useState<PdfLocateRequest | null>(null)
  const [zoomMode, setZoomMode] = useState<'fit' | number>('fit')
  const [effectiveScale, setEffectiveScale] = useState(1)
  const [mdFontSize, setMdFontSize] = useState<number>(loadSavedMdFontSize)
  const [imgZoom, setImgZoom] = useState(100)
  const [viewMode, setViewMode] = useState<ViewMode>('native')
  const [pages, setPages] = useState<Array<{ pageNum: number; sectionTitle: string; text: string }>>([])
  const [markdownPages, setMarkdownPages] = useState<MarkdownPage[]>([])
  const [markdownLoadedId, setMarkdownLoadedId] = useState<string | null>(null)
  const [markdownLoading, setMarkdownLoading] = useState(false)
  const [figures, setFigures] = useState<Array<{ index: number; filename: string; width: number; height: number }>>([])
  const [loading, setLoading] = useState(false)
  const [resizing, setResizing] = useState(false)
  const [searchOpen, setSearchOpen] = useState(false)
  const [searchQuery, setSearchQuery] = useState('')
  const [searchIdx, setSearchIdx] = useState(0)
  const [panelWidth, setPanelWidth] = useState(() =>
    typeof window !== 'undefined' ? Math.max(440, Math.min(700, Math.round(window.innerWidth * 0.48))) : 580
  )

  const draggingRef = useRef(false)
  const pageInputFocusedRef = useRef(false)
  const pageInputRef = useRef('1')
  pageInputRef.current = pageInput
  const siderRef = useRef<HTMLElement>(null)
  const searchInputRef = useRef<HTMLInputElement>(null)
  const lastPointerInSiderRef = useRef(false)
  const jumpSeqRef = useRef(0)

  const triggerJump = useCallback((targetPage: number) => {
    jumpSeqRef.current += 1
    setJumpRequest({ page: targetPage, seq: jumpSeqRef.current })
  }, [])

  const updateMdFontSize = useCallback((nextSize: number) => {
    const clamped = Math.max(12, Math.min(22, Math.round(nextSize)))
    setMdFontSize(clamped)
    try {
      window.localStorage.setItem(MD_FONT_STORAGE_KEY, String(clamped))
    } catch {
      // ignore
    }
  }, [])

  const stopResize = useCallback(() => {
    if (!draggingRef.current) return
    draggingRef.current = false
    setResizing(false)
    document.body.style.userSelect = ''
    document.body.style.cursor = ''
  }, [])

  // 打开或切换附件时初始化状态
  useEffect(() => {
    if (!attachment) {
      setCurrentAtt(null)
      setPages([])
      setMarkdownPages([])
      setMarkdownLoadedId(null)
      setFigures([])
      setPdfNumPages(0)
      setJumpRequest(null)
      setResolvedLocate(null)
      setSearchOpen(false)
      setSearchQuery('')
      return
    }
    setCurrentAtt(attachment)
    setMarkdownPages([])
    setMarkdownLoadedId(null)
    setPageNum(initialPage)
    setPageInput(String(initialPage))
    setStoreCurrentPage(initialPage)
    setPdfNumPages(attachment.pageCount || 0)
    triggerJump(initialPage)
    setZoomMode('fit')
    setImgZoom(100)
    setSearchQuery('')
    setSearchIdx(0)
    if (typeof window !== 'undefined' && window.innerWidth < 1360 && !isMobile) {
      setSiderCollapsed(true)
    }
    const isPdf = attachment.name.toLowerCase().endsWith('.pdf')
    setViewMode(isPdf ? 'native' : 'text')

    if (!attachment.isImage) {
      setLoading(true)
      void backendApi
        .getAttachmentPages(attachment.id)
        .then((res) => {
          setCurrentAtt(res.attachment)
          setPages(res.pages)
        })
        .catch(() => {})
        .finally(() => setLoading(false))
    }
  }, [attachment, initialPage, openSeq, isMobile, setStoreCurrentPage, triggerJump])

  // 响应来自左侧译文双击的精准定位请求（支持无角标长篇全文翻译结合锚点与全局进度跨页定位）
  useEffect(() => {
    if (!storeLocateRequest || !currentAtt) return
    if (storeLocateRequest.fileId !== currentAtt.id) return
    if (!currentAtt.name.toLowerCase().endsWith('.pdf')) return

    let targetPage = storeLocateRequest.pageNum
    if (storeLocateRequest.allowNeighborPages) {
      const searchSource =
        markdownPages.length > 0
          ? markdownPages.map((mp) => ({
              pageNum: mp.pageNum,
              text: mp.blocks.map((b) => b.runs.map((r) => r.text).join('')).join('\n'),
            }))
          : pages
      if (searchSource.length > 0) {
        targetPage = guessBestPageFromParsedPages(
          searchSource,
          storeLocateRequest.anchors,
          targetPage,
          storeLocateRequest.globalRatio
        )
      }
    }
    const total = Math.max(1, pdfNumPages || currentAtt.pageCount || pages.length || 1)
    const clamped = Math.max(1, Math.min(total, targetPage))

    // 若用户当前停留在插图模式则切回原文，已在 Markdown 或 PDF 原文时直接在当前视图精准定位
    if (viewMode === 'figures') {
      setViewMode('native')
    }
    setPageNum(clamped)
    setStoreCurrentPage(clamped)
    if (!pageInputFocusedRef.current && !isMultiPageSpec(pageInputRef.current)) {
      setPageInput(String(clamped))
    }
    setResolvedLocate({ ...storeLocateRequest, pageNum: clamped })
  }, [storeLocateRequest, currentAtt, pages, markdownPages, pdfNumPages, viewMode, setStoreCurrentPage])

  // 按需加载结构化 Markdown 精排阅读数据（切换至 Markdown 视图时自动触发并缓存）
  useEffect(() => {
    if (!currentAtt || currentAtt.isImage || viewMode !== 'text') return
    if (markdownLoadedId === currentAtt.id) return
    let cancelled = false
    setMarkdownLoading(true)
    void backendApi
      .getAttachmentMarkdown(currentAtt.id)
      .then((res) => {
        if (cancelled) return
        setMarkdownPages(res.pages)
        setMarkdownLoadedId(currentAtt.id)
      })
      .catch(() => {
        if (!cancelled) setMarkdownPages([])
      })
      .finally(() => {
        if (!cancelled) setMarkdownLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [currentAtt, viewMode, markdownLoadedId])

  // 计算跨全篇文档的页内搜索命中页（Markdown 视图下优先搜结构化合并后的干净文本，连字与断词均可命中）
  const searchHits = useMemo(() => {
    const q = searchQuery.trim().toLowerCase()
    if (!q) return []
    const sourcePages =
      viewMode === 'text' && markdownPages.length > 0
        ? markdownPages.map((mp) => ({
            pageNum: mp.pageNum,
            text: mp.blocks.map((b) => b.runs.map((r) => r.text).join('')).join('\n'),
          }))
        : pages
    if (sourcePages.length === 0) return []
    const hits: Array<{ pageNum: number; count: number }> = []
    for (const p of sourcePages) {
      const text = p.text.toLowerCase()
      let count = 0
      let pos = 0
      while (true) {
        const idx = text.indexOf(q, pos)
        if (idx === -1) break
        count += 1
        pos = idx + q.length
      }
      if (count > 0) {
        hits.push({ pageNum: p.pageNum, count })
      }
    }
    return hits
  }, [searchQuery, pages, viewMode, markdownPages])

  const totalSearchMatches = useMemo(
    () => searchHits.reduce((acc, h) => acc + h.count, 0),
    [searchHits]
  )

  const jumpToSearchHit = useCallback(
    (index: number) => {
      if (searchHits.length === 0) return
      const wrapped = ((index % searchHits.length) + searchHits.length) % searchHits.length
      setSearchIdx(wrapped)
      const targetPage = searchHits[wrapped].pageNum
      setPageNum(targetPage)
      setStoreCurrentPage(targetPage)
      if (!isMultiPageSpec(pageInputRef.current)) {
        setPageInput(String(targetPage))
      }
      triggerJump(targetPage)
    },
    [searchHits, setStoreCurrentPage, triggerJump]
  )

  // 搜索词变化时自动跳到首个命中页
  useEffect(() => {
    if (!searchOpen || searchHits.length === 0) {
      setSearchIdx(0)
      return
    }
    setSearchIdx(0)
    const firstPage = searchHits[0].pageNum
    setPageNum(firstPage)
    setStoreCurrentPage(firstPage)
    if (!isMultiPageSpec(pageInputRef.current)) {
      setPageInput(String(firstPage))
    }
    triggerJump(firstPage)
  }, [searchQuery, searchOpen, searchHits, setStoreCurrentPage, triggerJump])

  // 键盘快捷键：PDF 区域内 Ctrl+F 打开页内搜索；Esc 关闭搜索/侧栏；文本/插图模式下 ←/→ 翻页
  useEffect(() => {
    if (!currentAtt) return
    const total = Math.max(1, pdfNumPages || currentAtt.pageCount || pages.length || 1)

    const onKeyDown = (e: KeyboardEvent) => {
      if (
        (e.ctrlKey || e.metaKey) &&
        e.key.toLowerCase() === 'f' &&
        (viewMode === 'native' || viewMode === 'text')
      ) {
        const activeEl = document.activeElement
        const inSider =
          lastPointerInSiderRef.current ||
          Boolean(siderRef.current && activeEl && siderRef.current.contains(activeEl))
        if (inSider) {
          e.preventDefault()
          setSearchOpen(true)
          requestAnimationFrame(() => {
            searchInputRef.current?.focus()
            searchInputRef.current?.select()
          })
          return
        }
      }

      const tag = (e.target as HTMLElement | null)?.tagName
      if (tag === 'INPUT' || tag === 'TEXTAREA' || (e.target as HTMLElement | null)?.isContentEditable) {
        if (e.key === 'Escape' && searchOpen && e.target === searchInputRef.current) {
          setSearchOpen(false)
          setSearchQuery('')
        }
        return
      }
      if (e.key === 'Escape') {
        if (searchOpen) {
          setSearchOpen(false)
          setSearchQuery('')
        } else {
          close()
        }
      } else if (e.key === 'ArrowLeft' && total > 1 && viewMode === 'figures') {
        const prev = Math.max(1, pageNum - 1)
        setPageNum(prev)
        setPageInput(String(prev))
        setStoreCurrentPage(prev)
      } else if (e.key === 'ArrowRight' && total > 1 && viewMode === 'figures') {
        const next = Math.min(total, pageNum + 1)
        setPageNum(next)
        setPageInput(String(next))
        setStoreCurrentPage(next)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [currentAtt, pdfNumPages, pages.length, viewMode, searchOpen, pageNum, close, setStoreCurrentPage])

  useEffect(() => {
    if (!currentAtt || viewMode !== 'figures' || !currentAtt.name.toLowerCase().endsWith('.pdf')) {
      return
    }
    setLoading(true)
    void backendApi
      .listPdfPageImages(currentAtt.id, pageNum)
      .then((res) => setFigures(res.images))
      .catch(() => setFigures([]))
      .finally(() => setLoading(false))
  }, [currentAtt, pageNum, viewMode])

  // 拖拽调整分屏宽度（rAF 节流 + 四重释放）
  useEffect(() => {
    let rafId: number | null = null
    let pendingWidth: number | null = null

    const onMove = (e: MouseEvent) => {
      if (!draggingRef.current) return
      if (e.buttons === 0) {
        stopResize()
        return
      }
      const next = window.innerWidth - e.clientX
      const minW = 340
      const maxW = Math.max(480, Math.round(window.innerWidth * 0.78))
      pendingWidth = Math.max(minW, Math.min(maxW, next))
      if (rafId === null) {
        rafId = requestAnimationFrame(() => {
          rafId = null
          if (pendingWidth !== null) {
            setPanelWidth(pendingWidth)
          }
        })
      }
    }
    window.addEventListener('mousemove', onMove)
    window.addEventListener('mouseup', stopResize)
    window.addEventListener('pointerup', stopResize)
    window.addEventListener('blur', stopResize)
    return () => {
      window.removeEventListener('mousemove', onMove)
      window.removeEventListener('mouseup', stopResize)
      window.removeEventListener('pointerup', stopResize)
      window.removeEventListener('blur', stopResize)
      if (rafId !== null) cancelAnimationFrame(rafId)
    }
  }, [stopResize])

  // 滚轮滚动同步当前页（不会冲掉用户正在输入的手动范围）
  const handleViewerPageChange = useCallback(
    (nextPage: number) => {
      setPageNum(nextPage)
      setStoreCurrentPage(nextPage)
      if (!pageInputFocusedRef.current && !isMultiPageSpec(pageInputRef.current)) {
        setPageInput(String(nextPage))
      }
    },
    [setStoreCurrentPage]
  )

  const handleAskSelection = useCallback(
    ({ text, pageNum: pNum }: { text: string; pageNum: number; context: string }) => {
      if (!currentAtt) return
      const quoted = text.length > 480 ? `${text.slice(0, 480)}…` : text
      const snippet = `关于 [${currentAtt.name} p.${pNum}] 中这段内容：\n> ${quoted}\n\n请帮我解释一下：`
      attachExistingToDraft(activeId, currentAtt, [])
      appendDraftText(activeId, snippet)
      showToast({ text: `已将第 ${pNum} 页选中内容带入左侧输入框` })
      // 顺手聚焦左侧输入框，直接回车或补充问题即可发送
      requestAnimationFrame(() => {
        const ta = document.querySelector<HTMLTextAreaElement>('textarea')
        ta?.focus()
      })
    },
    [activeId, currentAtt]
  )

  const handleDoubleClickToSync = useCallback(
    (payload: { pageNum: number; clickedText: string; contextText: string; yRatio: number }) => {
      if (!currentAtt) return
      const total = Math.max(1, pdfNumPages || currentAtt.pageCount || markdownPages.length || pages.length || 1)
      const res = jumpFromPdfToTranslation({
        fileId: currentAtt.id,
        totalPages: total,
        ...payload,
      })
      if (!res.matched) {
        showToast({ text: `左侧对话暂未找到第 ${payload.pageNum} 页对应译文` })
      }
    },
    [currentAtt, pdfNumPages, markdownPages.length, pages.length]
  )

  if (!currentAtt) return null

  const isPdf = currentAtt.name.toLowerCase().endsWith('.pdf')
  const totalPages = Math.max(1, pdfNumPages || currentAtt.pageCount || pages.length || 1)
  const zoteroKey = isPdf ? resolveZoteroKey(currentAtt) : null
  const selectedSendPages = isPdf ? parsePageSpec(pageInput, totalPages, pageNum) : []

  const goToPage = (target: number) => {
    const clamped = Math.max(1, Math.min(totalPages, target))
    setPageNum(clamped)
    setPageInput(String(clamped))
    setStoreCurrentPage(clamped)
    triggerJump(clamped)
  }

  const applyPageInput = () => {
    const trimmed = pageInput.trim()
    if (!trimmed) {
      setPageInput(String(pageNum))
      return
    }
    const parsed = parsePageSpec(trimmed, totalPages, pageNum)
    if (parsed.length === 1 && /^\d+$/.test(trimmed)) {
      goToPage(parsed[0])
    } else if (parsed.length > 0) {
      setPageNum(parsed[0])
      setStoreCurrentPage(parsed[0])
      triggerJump(parsed[0])
    }
  }

  const handleAnalyzePages = () => {
    const targetPages = isPdf ? parsePageSpec(pageInput, totalPages, pageNum) : []
    attachExistingToDraft(activeId, currentAtt, targetPages)
    showToast({
      text: isPdf
        ? `已将${formatPagesLabel(targetPages)}加入左侧输入框，可直接提问`
        : `已将《${currentAtt.name}》加入左侧输入框`,
    })
  }

  const handleOpenInZotero = () => {
    if (!zoteroKey) return
    const targetPage = selectedSendPages[0] ?? pageNum
    const uri = `zotero://open-pdf/library/items/${encodeURIComponent(zoteroKey)}?page=${targetPage}`
    window.location.href = uri
    showToast({ text: `正在拉起 Zotero 7 打开第 ${targetPage} 页…` })
  }

  const handleRelink = async () => {
    try {
      const res = await backendApi.relinkFilePick(currentAtt.id)
      if (!res.cancelled && res.file) {
        setCurrentAtt(res.file)
        showToast({ text: '已重新关联本地文件' })
      }
    } catch (err) {
      showToast({ text: err instanceof Error ? err.message : '重新关联失败', type: 'error' })
    }
  }

  const stepPdfZoom = (delta: number) => {
    const base = zoomMode === 'fit' ? effectiveScale : zoomMode
    const next = Math.max(0.5, Math.min(2.4, Math.round((base + delta) * 100) / 100))
    setZoomMode(next)
  }

  const startResize = (e: ReactMouseEvent) => {
    e.preventDefault()
    draggingRef.current = true
    setResizing(true)
    document.body.style.userSelect = 'none'
    document.body.style.cursor = 'col-resize'
  }

  return (
    <>
      {resizing ? <div className="stepchat-resize-overlay" onMouseUp={stopResize} /> : null}
      <aside
        ref={siderRef}
        className={clsx('stepchat-reader-sider', isMobile && 'mobile')}
        style={isMobile ? undefined : { width: panelWidth }}
        aria-label="论文与附件阅读侧边栏"
        onMouseEnter={() => {
          lastPointerInSiderRef.current = true
        }}
        onMouseLeave={() => {
          lastPointerInSiderRef.current = false
        }}
      >
        {!isMobile ? (
          <div
            className={clsx('stepchat-reader-resizer', resizing && 'active')}
            title="左右拖拽调整分栏宽度"
            onMouseDown={startResize}
          />
        ) : null}

        <div className="stepchat-reader-header">
          <div className="stepchat-reader-title-wrap">
            <div className="stepchat-reader-title" title={currentAtt.name}>
              {currentAtt.name}
            </div>
            {currentAtt.mode === 'linked' ? (
              <span className="stepchat-tag-blue">本地引用</span>
            ) : null}
            {zoteroKey ? (
              <button
                type="button"
                className="stepchat-zotero-open-btn"
                onClick={handleOpenInZotero}
                title={`在 Zotero 7 中打开第 ${selectedSendPages[0] ?? pageNum} 页（适合画高亮与保存长期批注）`}
              >
                <span>Zotero 打开</span>
                <IconRightUpOutline14 />
              </button>
            ) : null}
          </div>
          <IconButton
            size="m"
            icon={<IconCloseOutline16 />}
            tooltip="关闭阅读侧边栏"
            onClick={close}
          />
        </div>

        {currentAtt.missing ? (
          <div className="stepchat-reader-alert">
            <div>原本地文件已移动或删除：{currentAtt.externalPath || currentAtt.name}</div>
            {currentAtt.mode === 'linked' ? (
              <Button size="s" onClick={() => void handleRelink()}>
                重新关联本地文件
              </Button>
            ) : null}
          </div>
        ) : null}

        {!currentAtt.isImage ? (
          <div className="stepchat-reader-toolbar">
            <div className="stepchat-reader-tabs">
              {isPdf ? (
                <>
                  <button
                    type="button"
                    className={clsx('stepchat-reader-tab', viewMode === 'native' && 'active')}
                    onClick={() => setViewMode('native')}
                    title="内置矢量 PDF 阅读器：滚轮自动同步页码、双击双向对照译文、划词即译"
                  >
                    PDF 原文
                  </button>
                  <button
                    type="button"
                    className={clsx('stepchat-reader-tab', viewMode === 'text' && 'active')}
                    onClick={() => {
                      setViewMode('text')
                      triggerJump(pageNum)
                    }}
                    title="精排 Markdown 连续阅读：自然段重构、标题层级与上标还原，精准单字划词即译"
                  >
                    Markdown
                  </button>
                  <button
                    type="button"
                    className={clsx('stepchat-reader-tab', viewMode === 'figures' && 'active')}
                    onClick={() => setViewMode('figures')}
                  >
                    插图
                  </button>
                </>
              ) : (
                <span className="stepchat-reader-tab active">Markdown</span>
              )}
            </div>

            <div className="stepchat-reader-controls">
              {isPdf && viewMode === 'native' ? (
                <div className="stepchat-reader-zoom">
                  <button
                    type="button"
                    className="stepchat-mini-btn compact"
                    title="缩小（也可用 Ctrl + 滚轮）"
                    onClick={() => stepPdfZoom(-0.15)}
                  >
                    −
                  </button>
                  <button
                    type="button"
                    className="stepchat-mini-btn compact"
                    title={zoomMode === 'fit' ? '当前已适应宽度' : '点击还原适应宽度'}
                    onClick={() => setZoomMode('fit')}
                  >
                    {zoomMode === 'fit' ? '适宽' : `${Math.round(effectiveScale * 100)}%`}
                  </button>
                  <button
                    type="button"
                    className="stepchat-mini-btn compact"
                    title="放大（也可用 Ctrl + 滚轮）"
                    onClick={() => stepPdfZoom(0.15)}
                  >
                    +
                  </button>
                </div>
              ) : viewMode === 'text' ? (
                <div className="stepchat-reader-zoom">
                  <button
                    type="button"
                    className="stepchat-mini-btn compact"
                    disabled={mdFontSize <= 12}
                    title="缩小字号（也可用 Ctrl + 滚轮）"
                    onClick={() => updateMdFontSize(mdFontSize - 1)}
                  >
                    A−
                  </button>
                  <button
                    type="button"
                    className="stepchat-mini-btn compact"
                    title="点击恢复默认字号（15px）"
                    onClick={() => updateMdFontSize(DEFAULT_MD_FONT_SIZE)}
                  >
                    {mdFontSize}px
                  </button>
                  <button
                    type="button"
                    className="stepchat-mini-btn compact"
                    disabled={mdFontSize >= 22}
                    title="放大字号（也可用 Ctrl + 滚轮）"
                    onClick={() => updateMdFontSize(mdFontSize + 1)}
                  >
                    A+
                  </button>
                </div>
              ) : null}

              {viewMode === 'native' || viewMode === 'text' ? (
                <button
                  type="button"
                  className={clsx('stepchat-mini-btn compact icon', searchOpen && 'active')}
                  title="文档全文搜索（快捷键 Ctrl+F）"
                  aria-label="文档全文搜索"
                  onClick={() => {
                    setSearchOpen((open) => {
                      const next = !open
                      if (next) {
                        requestAnimationFrame(() => searchInputRef.current?.focus())
                      } else {
                        setSearchQuery('')
                      }
                      return next
                    })
                  }}
                >
                  <SearchIcon />
                </button>
              ) : null}

              {totalPages > 1 ? (
                <div className="stepchat-reader-pager">
                  <button
                    type="button"
                    className="stepchat-mini-btn compact"
                    disabled={pageNum <= 1}
                    onClick={() => goToPage(pageNum - 1)}
                    title="上一页"
                  >
                    ‹
                  </button>
                  <input
                    type="text"
                    className="stepchat-page-input"
                    value={pageInput}
                    placeholder="5 或 3-5"
                    aria-label="页码或范围（如 5 或 3-5）"
                    title="随滚动实时同步；也可手输页码或范围（如 3-5，最多 4 页）发给模型识图"
                    onFocus={() => {
                      pageInputFocusedRef.current = true
                    }}
                    onChange={(e) => setPageInput(e.target.value.replace(/[^0-9,\-–—~，、\s]/g, ''))}
                    onBlur={() => {
                      pageInputFocusedRef.current = false
                      applyPageInput()
                    }}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') {
                        applyPageInput()
                        ;(e.currentTarget as HTMLInputElement).blur()
                      }
                    }}
                  />
                  <span className="stepchat-page-total">/ {totalPages}</span>
                  <button
                    type="button"
                    className="stepchat-mini-btn compact"
                    disabled={pageNum >= totalPages}
                    onClick={() => goToPage(pageNum + 1)}
                    title="下一页"
                  >
                    ›
                  </button>
                </div>
              ) : null}

              <Button
                size="s"
                onClick={handleAnalyzePages}
                title={
                  isPdf
                    ? '将当前页或指定范围（如 3-5，最多 4 页）转为高清页面图附带给视觉模型'
                    : '附加至左侧输入框'
                }
              >
                {isPdf ? `发${formatPagesLabel(selectedSendPages)}给模型` : '附加提问'}
              </Button>
            </div>
          </div>
        ) : (
          <div className="stepchat-reader-toolbar">
            <div className="stepchat-reader-zoom">
              <button
                type="button"
                className="stepchat-mini-btn"
                title="缩小"
                onClick={() => setImgZoom((z) => Math.max(50, z - 20))}
              >
                −
              </button>
              <button
                type="button"
                className="stepchat-mini-btn"
                title="重置缩放"
                onClick={() => setImgZoom(100)}
              >
                {imgZoom}%
              </button>
              <button
                type="button"
                className="stepchat-mini-btn"
                title="放大"
                onClick={() => setImgZoom((z) => Math.min(240, z + 20))}
              >
                +
              </button>
            </div>
            <Button size="s" onClick={handleAnalyzePages}>
              附加提问
            </Button>
          </div>
        )}

        {(viewMode === 'native' || viewMode === 'text') && searchOpen ? (
          <div className="stepchat-pdf-searchbar">
            <SearchIcon />
            <input
              ref={searchInputRef}
              type="text"
              className="stepchat-pdf-search-input"
              value={searchQuery}
              placeholder="在整篇 PDF 中搜索英文词或数字（Enter 下一个）"
              onChange={(e) => setSearchQuery(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  e.preventDefault()
                  jumpToSearchHit(e.shiftKey ? searchIdx - 1 : searchIdx + 1)
                } else if (e.key === 'Escape') {
                  setSearchOpen(false)
                  setSearchQuery('')
                }
              }}
            />
            {searchQuery.trim() ? (
              <span className="stepchat-pdf-search-count">
                {searchHits.length > 0
                  ? `${searchIdx + 1}/${searchHits.length} 页（共 ${totalSearchMatches} 处）`
                  : '无匹配'}
              </span>
            ) : null}
            <button
              type="button"
              className="stepchat-mini-btn compact"
              disabled={searchHits.length === 0}
              onClick={() => jumpToSearchHit(searchIdx - 1)}
              title="上一个命中页（Shift+Enter）"
            >
              ‹
            </button>
            <button
              type="button"
              className="stepchat-mini-btn compact"
              disabled={searchHits.length === 0}
              onClick={() => jumpToSearchHit(searchIdx + 1)}
              title="下一个命中页（Enter）"
            >
              ›
            </button>
            <button
              type="button"
              className="stepchat-mini-btn compact"
              onClick={() => {
                setSearchOpen(false)
                setSearchQuery('')
              }}
              title="关闭搜索"
            >
              ×
            </button>
          </div>
        ) : null}

        <div
          className={clsx(
            'stepchat-reader-body',
            (viewMode === 'native' || viewMode === 'text') && !currentAtt.isImage && 'native-mode'
          )}
        >
          {currentAtt.isImage ? (
            <div className="stepchat-reader-img-wrap">
              <img
                src={getFileContentUrl(currentAtt.id)}
                alt={currentAtt.name}
                style={{ width: `${imgZoom}%`, maxWidth: imgZoom <= 100 ? '100%' : 'none' }}
              />
            </div>
          ) : viewMode === 'native' && isPdf && !currentAtt.missing ? (
            <PdfJsViewer
              attachmentId={currentAtt.id}
              docName={currentAtt.name}
              url={`${getFileContentUrl(currentAtt.id)}?inline=1`}
              jumpRequest={jumpRequest}
              locateRequest={resolvedLocate}
              zoomMode={zoomMode}
              resizing={resizing}
              searchQuery={searchOpen ? searchQuery : ''}
              onCurrentPageChange={handleViewerPageChange}
              onNumPagesLoad={setPdfNumPages}
              onEffectiveScaleChange={setEffectiveScale}
              onRequestZoomChange={setZoomMode}
              onAskSelection={handleAskSelection}
              onDoubleClickToSync={handleDoubleClickToSync}
            />
          ) : viewMode === 'figures' && isPdf ? (
            <div className="stepchat-reader-figures">
              {loading ? (
                <div className="stepchat-reader-hint">正在按需提取本页插图...</div>
              ) : figures.length === 0 ? (
                <div className="stepchat-reader-hint">
                  本页未检测到独立位图插图（矢量光路图或公式图可直接点击「发第 {pageNum} 页给模型」由视觉能力精准识图）。
                </div>
              ) : (
                figures.map((fig) => (
                  <div key={fig.filename} className="stepchat-reader-fig-card">
                    <img
                      src={`/api/files/cache-image/${encodeURIComponent(fig.filename)}`}
                      alt={`图 ${fig.index + 1}`}
                    />
                    <div>
                      图 {fig.index + 1} · {fig.width} × {fig.height}
                    </div>
                  </div>
                ))
              )}
            </div>
          ) : (
            <PdfMarkdownViewer
              attachmentId={currentAtt.id}
              docName={currentAtt.name}
              pages={markdownPages}
              loading={markdownLoading}
              fontSize={mdFontSize}
              jumpRequest={jumpRequest}
              locateRequest={resolvedLocate}
              searchQuery={searchOpen ? searchQuery : ''}
              onCurrentPageChange={handleViewerPageChange}
              onFontSizeChange={updateMdFontSize}
              onAskSelection={handleAskSelection}
              onDoubleClickToSync={handleDoubleClickToSync}
            />
          )}
        </div>
      </aside>
    </>
  )
}
