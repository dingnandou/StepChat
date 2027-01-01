import clsx from 'clsx'
import * as pdfjsLib from 'pdfjs-dist'
import type { PDFDocumentProxy, RenderTask } from 'pdfjs-dist'
import {
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type MouseEvent as ReactMouseEvent,
} from 'react'
import {
  extractSurroundingEnglishContext,
  locatePdfRegionInTextLayer,
  type NormalizedRect,
  type PdfLocateRequest,
} from '../../services/pdfSync.js'
import {
  cleanSelectedText,
  SelectionTranslatePopover,
  type SelectionTarget,
} from './SelectionTranslatePopover.js'

// 托管在 /static/js/pdf.worker.min.js（.js 扩展名规避 Windows .mjs MIME 异常）
pdfjsLib.GlobalWorkerOptions.workerSrc = '/static/js/pdf.worker.min.js'

const RENDER_WINDOW_RADIUS = 2 // 当前视野 ±2 页，最多同时存活 5 页 Canvas

/**
 * 复刻 PDF.js 官方 TextLayerBuilder 的 endOfContent 动态锚点防漂移机制：
 * 解决在 Edge/Chromium 中拖选单个单词稍越出 span 边界时把整栏/整段后续文字卷入的原生选区 Bug。
 */
const registeredTextLayers = new Map<HTMLElement, HTMLDivElement>()
let selectionGuardAbort: AbortController | null = null

const resetEndOfContent = (endDiv: HTMLDivElement, textLayer: HTMLElement) => {
  if (endDiv.parentElement !== textLayer || textLayer.lastElementChild !== endDiv) {
    textLayer.append(endDiv)
  }
  endDiv.style.width = ''
  endDiv.style.height = ''
  textLayer.classList.remove('selecting')
}

const ensureGlobalSelectionGuard = () => {
  if (selectionGuardAbort) return
  selectionGuardAbort = new AbortController()
  const { signal } = selectionGuardAbort
  let isPointerDown = false
  let prevRange: Range | null = null

  const resetAll = () => {
    prevRange = null
    registeredTextLayers.forEach((endDiv, textLayer) => resetEndOfContent(endDiv, textLayer))
  }

  document.addEventListener(
    'pointerdown',
    () => {
      isPointerDown = true
    },
    { signal }
  )
  document.addEventListener(
    'pointerup',
    () => {
      isPointerDown = false
      resetAll()
    },
    { signal }
  )
  window.addEventListener(
    'blur',
    () => {
      isPointerDown = false
      resetAll()
    },
    { signal }
  )
  document.addEventListener(
    'keyup',
    () => {
      if (!isPointerDown) resetAll()
    },
    { signal }
  )

  document.addEventListener(
    'selectionchange',
    () => {
      const selection = document.getSelection()
      if (!selection || selection.rangeCount === 0) {
        resetAll()
        return
      }
      const activeLayers = new Set<HTMLElement>()
      for (let i = 0; i < selection.rangeCount; i++) {
        const r = selection.getRangeAt(i)
        for (const layerDiv of registeredTextLayers.keys()) {
          if (!activeLayers.has(layerDiv) && r.intersectsNode(layerDiv)) {
            activeLayers.add(layerDiv)
          }
        }
      }
      if (activeLayers.size === 0) {
        resetAll()
        return
      }
      for (const [layerDiv, endDiv] of registeredTextLayers) {
        if (activeLayers.has(layerDiv)) {
          layerDiv.classList.add('selecting')
        } else {
          resetEndOfContent(endDiv, layerDiv)
        }
      }

      const range = selection.getRangeAt(0)
      const modifyStart =
        prevRange !== null &&
        (range.compareBoundaryPoints(Range.END_TO_END, prevRange) === 0 ||
          range.compareBoundaryPoints(Range.START_TO_END, prevRange) === 0)
      let anchor: Node | null = modifyStart ? range.startContainer : range.endContainer
      if (anchor.nodeType === Node.TEXT_NODE) {
        anchor = anchor.parentNode
      }
      const anchorEl = anchor instanceof HTMLElement ? anchor : null
      const parentTextLayer = anchorEl?.parentElement?.closest<HTMLElement>('.textLayer')
      const endDiv = parentTextLayer ? registeredTextLayers.get(parentTextLayer) : undefined
      if (endDiv && parentTextLayer && anchorEl?.parentElement && anchorEl !== endDiv) {
        endDiv.style.width = parentTextLayer.style.width
        endDiv.style.height = parentTextLayer.style.height
        try {
          anchorEl.parentElement.insertBefore(endDiv, modifyStart ? anchorEl : anchorEl.nextSibling)
        } catch {
          // ignore DOM detachment race
        }
      }
      prevRange = range.cloneRange()
    },
    { signal }
  )
}

const registerTextLayerSelectionGuard = (textLayerEl: HTMLElement): (() => void) => {
  const endDiv = document.createElement('div')
  endDiv.className = 'endOfContent'
  textLayerEl.append(endDiv)

  const onMouseDown = () => {
    textLayerEl.classList.add('selecting')
  }
  textLayerEl.addEventListener('mousedown', onMouseDown)
  registeredTextLayers.set(textLayerEl, endDiv)
  ensureGlobalSelectionGuard()

  return () => {
    textLayerEl.removeEventListener('mousedown', onMouseDown)
    registeredTextLayers.delete(textLayerEl)
    endDiv.remove()
    textLayerEl.classList.remove('selecting')
    if (registeredTextLayers.size === 0 && selectionGuardAbort) {
      selectionGuardAbort.abort()
      selectionGuardAbort = null
    }
  }
}

type PageDim = { width: number; height: number }

type SyncBoxHighlight = {
  pageNum: number
  rect: NormalizedRect
  seq: number
}

/** 单页懒渲染组件：负责高清 Canvas 绘制 + 官方 TextLayer（带选词防漂移锁）+ 高亮框叠加 */
const PdfPageView = memo(function PdfPageView({
  pdfDoc,
  pageNum,
  baseDim,
  scale,
  shouldRender,
  highlightRect,
  highlightSeq,
  searchQuery,
  onTextLayerReady,
  onDoubleClickPage,
}: {
  pdfDoc: PDFDocumentProxy
  pageNum: number
  baseDim: PageDim
  scale: number
  shouldRender: boolean
  highlightRect: NormalizedRect | null
  highlightSeq: number
  searchQuery: string
  onTextLayerReady: (pageNum: number, textLayerEl: HTMLElement) => void
  onDoubleClickPage: (
    pageNum: number,
    textLayerEl: HTMLElement,
    e: ReactMouseEvent<HTMLDivElement>
  ) => void
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const textLayerRef = useRef<HTMLDivElement>(null)
  const [rendered, setRendered] = useState(false)

  // 统一使用 Math.floor 与 Canvas/Viewport 精确对齐，杜绝 1px 错位
  const cssWidth = Math.max(120, Math.floor(baseDim.width * scale))
  const cssHeight = Math.max(160, Math.floor(baseDim.height * scale))

  useEffect(() => {
    const canvas = canvasRef.current
    const textLayerEl = textLayerRef.current

    if (!shouldRender) {
      setRendered(false)
      if (canvas) {
        canvas.width = 0
        canvas.height = 0
      }
      if (textLayerEl) {
        textLayerEl.replaceChildren()
      }
      return
    }

    let cancelled = false
    let renderTask: RenderTask | null = null
    let textLayerInstance: pdfjsLib.TextLayer | null = null
    let cleanupGuard: (() => void) | null = null

    const run = async () => {
      try {
        const page = await pdfDoc.getPage(pageNum)
        if (cancelled) return

        const viewport = page.getViewport({ scale })
        const dpr = Math.min(window.devicePixelRatio || 1, 2)

        if (canvas) {
          const ctx = canvas.getContext('2d', { alpha: false })
          if (ctx) {
            canvas.width = Math.max(1, Math.floor(viewport.width * dpr))
            canvas.height = Math.max(1, Math.floor(viewport.height * dpr))
            canvas.style.width = `${Math.floor(viewport.width)}px`
            canvas.style.height = `${Math.floor(viewport.height)}px`
            renderTask = page.render({
              canvasContext: ctx,
              viewport,
              transform: dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : undefined,
            })
            await renderTask.promise
          }
        }
        if (cancelled) return
        setRendered(true)

        if (textLayerEl) {
          textLayerEl.replaceChildren()
          const textContent = await page.getTextContent()
          if (cancelled) return
          textLayerInstance = new pdfjsLib.TextLayer({
            textContentSource: textContent,
            container: textLayerEl,
            viewport,
          })
          await textLayerInstance.render()
          if (!cancelled) {
            cleanupGuard = registerTextLayerSelectionGuard(textLayerEl)
            onTextLayerReady(pageNum, textLayerEl)
          }
        }
      } catch (err) {
        if (!cancelled && (err as { name?: string })?.name !== 'RenderingCancelledException') {
          setRendered(false)
        }
      }
    }

    void run()

    return () => {
      cancelled = true
      cleanupGuard?.()
      try {
        renderTask?.cancel()
      } catch {
        // ignore
      }
      try {
        textLayerInstance?.cancel()
      } catch {
        // ignore
      }
    }
  }, [pdfDoc, pageNum, scale, shouldRender, onTextLayerReady])

  // 页内搜索关键词高亮
  useEffect(() => {
    const textLayerEl = textLayerRef.current
    if (!textLayerEl || !shouldRender) return
    const q = searchQuery.trim().toLowerCase()
    const spans = textLayerEl.querySelectorAll<HTMLElement>('span')
    for (const sp of spans) {
      if (q && (sp.textContent || '').toLowerCase().includes(q)) {
        sp.classList.add('stepchat-pdf-search-hit')
      } else {
        sp.classList.remove('stepchat-pdf-search-hit')
      }
    }
  }, [searchQuery, shouldRender, rendered])

  return (
    <div
      className="stepchat-pdf-page"
      data-page-num={pageNum}
      style={
        {
          width: cssWidth,
          height: cssHeight,
          '--scale-factor': String(scale),
        } as React.CSSProperties
      }
    >
      {shouldRender ? (
        <>
          <canvas ref={canvasRef} className="stepchat-pdf-canvas" />
          <div
            ref={textLayerRef}
            className="textLayer stepchat-pdf-text-layer"
            onDoubleClick={(e) => {
              if (textLayerRef.current) {
                onDoubleClickPage(pageNum, textLayerRef.current, e)
              }
            }}
          />
          {!rendered ? <div className="stepchat-pdf-page-loading">第 {pageNum} 页渲染中…</div> : null}
        </>
      ) : (
        <div className="stepchat-pdf-page-placeholder">第 {pageNum} 页</div>
      )}

      {highlightRect ? (
        <div
          key={`hl-${highlightSeq}`}
          className="stepchat-pdf-sync-box"
          style={{
            left: `${highlightRect.left * 100}%`,
            top: `${highlightRect.top * 100}%`,
            width: `${highlightRect.width * 100}%`,
            height: `${highlightRect.height * 100}%`,
          }}
        />
      ) : null}

      <div className="stepchat-pdf-page-badge">{pageNum}</div>
    </div>
  )
})

export type PdfJsViewerProps = {
  attachmentId: string
  docName: string
  url: string
  jumpRequest: { page: number; seq: number } | null
  locateRequest: PdfLocateRequest | null
  zoomMode: 'fit' | number
  resizing: boolean
  searchQuery?: string
  onCurrentPageChange: (page: number) => void
  onNumPagesLoad?: (numPages: number) => void
  onEffectiveScaleChange?: (scale: number) => void
  onRequestZoomChange?: (nextScale: number) => void
  onAskSelection: (payload: { text: string; pageNum: number; context: string }) => void
  onDoubleClickToSync: (payload: {
    pageNum: number
    clickedText: string
    contextText: string
    yRatio: number
  }) => void
}

export const PdfJsViewer = ({
  attachmentId,
  docName,
  url,
  jumpRequest,
  locateRequest,
  zoomMode,
  resizing,
  searchQuery = '',
  onCurrentPageChange,
  onNumPagesLoad,
  onEffectiveScaleChange,
  onRequestZoomChange,
  onAskSelection,
  onDoubleClickToSync,
}: PdfJsViewerProps) => {
  const scrollRef = useRef<HTMLDivElement>(null)
  const [pdfDoc, setPdfDoc] = useState<PDFDocumentProxy | null>(null)
  const [pageDims, setPageDims] = useState<PageDim[]>([])
  const [loadError, setLoadError] = useState<string | null>(null)
  const [loadingDoc, setLoadingDoc] = useState(true)
  const [containerWidth, setContainerWidth] = useState(520)
  const [visiblePage, setVisiblePage] = useState(() => jumpRequest?.page ?? 1)
  const [syncHighlight, setSyncHighlight] = useState<SyncBoxHighlight | null>(null)
  const [selectionTarget, setSelectionTarget] = useState<SelectionTarget | null>(null)

  const resizingRef = useRef(resizing)
  resizingRef.current = resizing
  const programmaticUntilRef = useRef(0)
  const visiblePageRef = useRef(1)
  visiblePageRef.current = visiblePage
  const textLayerMapRef = useRef<Map<number, HTMLElement>>(new Map())
  const pendingLocateRef = useRef<PdfLocateRequest | null>(null)
  const highlightTimerRef = useRef<number | null>(null)

  const clearSelectionPopover = useCallback(() => {
    setSelectionTarget(null)
  }, [])

  // 1. 加载 PDF 文档（在独立 Worker 解码，不阻塞主线程）
  useEffect(() => {
    let cancelled = false
    let loadedDoc: PDFDocumentProxy | null = null
    setLoadingDoc(true)
    setLoadError(null)
    setPdfDoc(null)
    setPageDims([])
    setSyncHighlight(null)
    setSelectionTarget(null)
    textLayerMapRef.current.clear()

    const loadingTask = pdfjsLib.getDocument({
      url,
      cMapUrl: '/static/pdfjs/cmaps/',
      cMapPacked: true,
      standardFontDataUrl: '/static/pdfjs/standard_fonts/',
      disableAutoFetch: false,
      disableStream: false,
    })

    loadingTask.promise
      .then(async (doc) => {
        if (cancelled) {
          void doc.destroy()
          return
        }
        loadedDoc = doc
        const total = doc.numPages
        onNumPagesLoad?.(total)

        const firstPage = await doc.getPage(1)
        if (cancelled) return
        const vp1 = firstPage.getViewport({ scale: 1 })
        const initialDims: PageDim[] = Array.from({ length: total }, () => ({
          width: vp1.width,
          height: vp1.height,
        }))
        setPageDims(initialDims)
        setPdfDoc(doc)
        setLoadingDoc(false)

        if (total > 1) {
          const updated = [...initialDims]
          let changed = false
          for (let p = 2; p <= total; p++) {
            if (cancelled) return
            try {
              const pg = await doc.getPage(p)
              const vp = pg.getViewport({ scale: 1 })
              if (Math.abs(vp.width - vp1.width) > 2 || Math.abs(vp.height - vp1.height) > 2) {
                updated[p - 1] = { width: vp.width, height: vp.height }
                changed = true
              }
            } catch {
              // ignore single page metadata failure
            }
          }
          if (!cancelled && changed) {
            setPageDims(updated)
          }
        }
      })
      .catch((err) => {
        if (cancelled) return
        setLoadError(err instanceof Error ? err.message : 'PDF 加载失败')
        setLoadingDoc(false)
      })

    return () => {
      cancelled = true
      void loadingTask.destroy()
      if (loadedDoc) {
        void loadedDoc.destroy()
      }
    }
  }, [url, onNumPagesLoad])

  // 2. 监听容器宽度变化（拖拽期间暂停，松手防抖重绘）
  useEffect(() => {
    const el = scrollRef.current
    if (!el) return
    let timer: number | null = null

    const updateWidth = () => {
      const w = Math.max(260, el.clientWidth - 28)
      setContainerWidth((prev) => (Math.abs(prev - w) >= 4 ? w : prev))
    }
    updateWidth()

    const observer = new ResizeObserver(() => {
      if (resizingRef.current) return
      if (timer !== null) window.clearTimeout(timer)
      timer = window.setTimeout(updateWidth, 140)
    })
    observer.observe(el)

    return () => {
      observer.disconnect()
      if (timer !== null) window.clearTimeout(timer)
    }
  }, [])

  useEffect(() => {
    if (resizing) return
    const el = scrollRef.current
    if (!el) return
    const timer = window.setTimeout(() => {
      const w = Math.max(260, el.clientWidth - 28)
      setContainerWidth((prev) => (Math.abs(prev - w) >= 4 ? w : prev))
    }, 80)
    return () => window.clearTimeout(timer)
  }, [resizing])

  // 3. 计算有效缩放比例
  const effectiveScale = useMemo(() => {
    const refWidth = pageDims[0]?.width || 595
    if (zoomMode === 'fit') {
      const s = containerWidth / refWidth
      return Math.max(0.5, Math.min(2.4, Math.round(s * 100) / 100))
    }
    return Math.max(0.5, Math.min(2.4, zoomMode))
  }, [zoomMode, containerWidth, pageDims])

  useEffect(() => {
    onEffectiveScaleChange?.(effectiveScale)
  }, [effectiveScale, onEffectiveScaleChange])

  const scrollToPage = useCallback((targetPage: number, yRatio?: number, smooth = false) => {
    const container = scrollRef.current
    if (!container) return
    const pageEl = container.querySelector<HTMLElement>(`.stepchat-pdf-page[data-page-num="${targetPage}"]`)
    if (!pageEl) return

    programmaticUntilRef.current = performance.now() + 520
    setVisiblePage(targetPage)

    const containerRect = container.getBoundingClientRect()
    const pageRect = pageEl.getBoundingClientRect()
    const pageTopInScroll = pageRect.top - containerRect.top + container.scrollTop
    let targetTop = pageTopInScroll - 10
    if (typeof yRatio === 'number') {
      targetTop =
        pageTopInScroll + pageRect.height * yRatio - Math.max(60, container.clientHeight * 0.34)
    }
    container.scrollTo({
      top: Math.max(0, targetTop),
      behavior: smooth ? 'smooth' : 'auto',
    })
  }, [])

  const flashSyncBox = useCallback((pageNum: number, rect: NormalizedRect, seq: number) => {
    if (highlightTimerRef.current !== null) {
      window.clearTimeout(highlightTimerRef.current)
    }
    setSyncHighlight({ pageNum, rect, seq })
    highlightTimerRef.current = window.setTimeout(() => {
      setSyncHighlight((prev) => (prev && prev.seq === seq ? null : prev))
      highlightTimerRef.current = null
    }, 2800)
  }, [])

  const applyLocateOnTextLayer = useCallback(
    (req: PdfLocateRequest, textLayerEl: HTMLElement) => {
      const hit = locatePdfRegionInTextLayer(textLayerEl, req.anchors, req.relativeIndex)
      if (!hit) return
      scrollToPage(req.pageNum, hit.rect.top + hit.rect.height * 0.35, true)
      flashSyncBox(req.pageNum, hit.rect, req.seq)
    },
    [scrollToPage, flashSyncBox]
  )

  const handleTextLayerReady = useCallback(
    (pageNum: number, textLayerEl: HTMLElement) => {
      textLayerMapRef.current.set(pageNum, textLayerEl)
      const pending = pendingLocateRef.current
      if (pending && pending.pageNum === pageNum) {
        pendingLocateRef.current = null
        requestAnimationFrame(() => applyLocateOnTextLayer(pending, textLayerEl))
      }
    },
    [applyLocateOnTextLayer]
  )

  useEffect(() => {
    if (!jumpRequest || !pdfDoc || pageDims.length === 0) return
    const clamped = Math.max(1, Math.min(pageDims.length, jumpRequest.page))
    const id = requestAnimationFrame(() => {
      scrollToPage(clamped, undefined, false)
    })
    return () => cancelAnimationFrame(id)
  }, [jumpRequest, pdfDoc, pageDims.length, scrollToPage])

  useEffect(() => {
    if (!locateRequest || !pdfDoc || pageDims.length === 0) return
    if (locateRequest.fileId !== attachmentId) return
    const clamped = Math.max(1, Math.min(pageDims.length, locateRequest.pageNum))
    const req: PdfLocateRequest = { ...locateRequest, pageNum: clamped }

    const existingLayer = textLayerMapRef.current.get(clamped)
    if (existingLayer && existingLayer.isConnected && existingLayer.childElementCount > 0) {
      pendingLocateRef.current = null
      applyLocateOnTextLayer(req, existingLayer)
    } else {
      pendingLocateRef.current = req
      scrollToPage(clamped, Math.max(0, Math.min(0.85, req.relativeIndex * 0.75)), false)
    }
  }, [locateRequest, attachmentId, pdfDoc, pageDims.length, applyLocateOnTextLayer, scrollToPage])

  // 滚轮滚动实时检测当前页
  useEffect(() => {
    const container = scrollRef.current
    if (!container || pageDims.length === 0) return
    let rafId: number | null = null

    const detectCurrentPage = () => {
      rafId = null
      const pageNodes = container.querySelectorAll<HTMLElement>('.stepchat-pdf-page')
      if (pageNodes.length === 0) return

      const cRect = container.getBoundingClientRect()
      const focusY = cRect.top + Math.min(180, cRect.height * 0.32)
      let bestPage = visiblePageRef.current
      let bestDist = Infinity

      for (const node of pageNodes) {
        const r = node.getBoundingClientRect()
        const pNum = Number(node.dataset.pageNum || '1')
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
        setVisiblePage(bestPage)
        if (performance.now() >= programmaticUntilRef.current) {
          onCurrentPageChange(bestPage)
        }
      }
    }

    const onScroll = () => {
      if (rafId === null) {
        rafId = requestAnimationFrame(detectCurrentPage)
      }
    }

    container.addEventListener('scroll', onScroll, { passive: true })
    return () => {
      container.removeEventListener('scroll', onScroll)
      if (rafId !== null) cancelAnimationFrame(rafId)
    }
  }, [pageDims.length, onCurrentPageChange])

  // Ctrl + 滚轮缩放
  useEffect(() => {
    const container = scrollRef.current
    if (!container || !onRequestZoomChange) return
    const onWheel = (e: WheelEvent) => {
      if (!e.ctrlKey) return
      e.preventDefault()
      const delta = e.deltaY < 0 ? 0.12 : -0.12
      const next = Math.max(0.5, Math.min(2.4, Math.round((effectiveScale + delta) * 100) / 100))
      onRequestZoomChange(next)
    }
    container.addEventListener('wheel', onWheel, { passive: false })
    return () => container.removeEventListener('wheel', onWheel)
  }, [effectiveScale, onRequestZoomChange])

  // 划词浮窗检测
  const handleMouseUp = useCallback((e: ReactMouseEvent<HTMLDivElement>) => {
    if ((e.target as HTMLElement | null)?.closest('.stepchat-pdf-popover')) return
    requestAnimationFrame(() => {
      const sel = window.getSelection()
      if (!sel || sel.isCollapsed || sel.rangeCount === 0) {
        setSelectionTarget(null)
        return
      }
      const range = sel.getRangeAt(0)
      const containerEl =
        range.commonAncestorContainer instanceof HTMLElement
          ? range.commonAncestorContainer
          : range.commonAncestorContainer.parentElement
      const textLayerEl = containerEl?.closest<HTMLElement>('.stepchat-pdf-text-layer')
      if (!textLayerEl || !scrollRef.current?.contains(textLayerEl)) return

      const cleaned = cleanSelectedText(sel.toString())
      if (cleaned.length < 2 || cleaned.length > 1500) return

      const pageEl = textLayerEl.closest<HTMLElement>('.stepchat-pdf-page')
      const pageNum = Number(pageEl?.dataset.pageNum || visiblePageRef.current)
      const rect = range.getBoundingClientRect()
      if (rect.width <= 0 && rect.height <= 0) return

      const context = extractSurroundingEnglishContext(textLayerEl, sel.anchorNode, cleaned)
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

  // 双击 PDF 文字层：右 -> 左跳到左侧对应中文译文
  const handleDoubleClickPage = useCallback(
    (pageNum: number, textLayerEl: HTMLElement, e: ReactMouseEvent<HTMLDivElement>) => {
      const layerRect = textLayerEl.getBoundingClientRect()
      const yRatio =
        layerRect.height > 0 ? Math.max(0, Math.min(1, (e.clientY - layerRect.top) / layerRect.height)) : 0.5
      const selText = cleanSelectedText(window.getSelection()?.toString() || '')
      const targetNode = e.target instanceof Node ? e.target : null
      const clickedText = selText || ((e.target as HTMLElement | null)?.textContent || '').trim()
      const contextText = extractSurroundingEnglishContext(textLayerEl, targetNode, clickedText)
      onDoubleClickToSync({ pageNum, clickedText, contextText, yRatio })
    },
    [onDoubleClickToSync]
  )

  if (loadError) {
    return (
      <div className="stepchat-pdf-state">
        <div>PDF 渲染失败：{loadError}</div>
      </div>
    )
  }

  if (loadingDoc || !pdfDoc) {
    return (
      <div className="stepchat-pdf-state">
        <div>正在加载矢量 PDF 文档…</div>
      </div>
    )
  }

  return (
    <div
      ref={scrollRef}
      className={clsx('stepchat-pdf-scroll', resizing && 'is-resizing')}
      onMouseUp={handleMouseUp}
    >
      <div className="stepchat-pdf-pages">
        {pageDims.map((dim, idx) => {
          const pNum = idx + 1
          const shouldRender = Math.abs(pNum - visiblePage) <= RENDER_WINDOW_RADIUS
          return (
            <PdfPageView
              key={`${attachmentId}-p-${pNum}`}
              pdfDoc={pdfDoc}
              pageNum={pNum}
              baseDim={dim}
              scale={effectiveScale}
              shouldRender={shouldRender}
              highlightRect={syncHighlight?.pageNum === pNum ? syncHighlight.rect : null}
              highlightSeq={syncHighlight?.seq ?? 0}
              searchQuery={searchQuery}
              onTextLayerReady={handleTextLayerReady}
              onDoubleClickPage={handleDoubleClickPage}
            />
          )
        })}
      </div>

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
