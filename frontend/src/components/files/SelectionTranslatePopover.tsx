import clsx from 'clsx'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { backendApi } from '../../services/backend.js'
import { useSettings } from '../../services/settings.js'
import { showToast } from '../base/toastState.js'

const MAX_TRANSLATE_CACHE = 240
const quickTranslateCache = new Map<string, string>()

const setTranslateCache = (key: string, value: string) => {
  if (quickTranslateCache.size >= MAX_TRANSLATE_CACHE) {
    const oldest = quickTranslateCache.keys().next().value
    if (oldest !== undefined) quickTranslateCache.delete(oldest)
  }
  quickTranslateCache.set(key, value)
}

/** 清理划词产生的英文连字符断词、多余换行及单字两端误触标点 */
export const cleanSelectedText = (raw: string): string => {
  const collapsed = raw
    .replace(/([A-Za-z])-\s*\r?\n\s*([a-z])/g, '$1$2')
    .replace(/\r?\n+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
  if (!collapsed) return ''
  // 若仅选中 1~3 个词且两端粘着孤立标点（如 ", unprecedented."），自动剥干净提高查词体验
  const words = collapsed.split(' ')
  if (words.length <= 3) {
    const trimmedPunct = collapsed.replace(/^[,.;:!?'"“”‘’()[\]{}]+|[,.;:!?'"“”‘’()[\]{}]+$/g, '').trim()
    if (trimmedPunct.length >= 2) return trimmedPunct
  }
  return collapsed
}

/** 将速译返回的轻量 **加粗** 与换行渲染为干净内联节点 */
const renderQuickResult = (raw: string) => {
  const lines = raw.split(/\r?\n/)
  return lines.map((line, lineIdx) => {
    const parts = line.split(/(\*\*[^*]+\*\*)/g)
    return (
      <div key={lineIdx} className="stepchat-pdf-popover-line">
        {parts.map((seg, i) =>
          seg.startsWith('**') && seg.endsWith('**') && seg.length > 4 ? (
            <strong key={i}>{seg.slice(2, -2)}</strong>
          ) : (
            <span key={i}>{seg}</span>
          )
        )}
      </div>
    )
  })
}

export type SelectionTarget = {
  text: string
  context: string
  pageNum: number
  x: number
  y: number
  below: boolean
}

type PopoverMode = 'actions' | 'translating' | 'translated' | 'error'

/**
 * PDF 原文与 Markdown 精排阅读器共用的划词速译浮窗：
 * - 划选松手先弹极简 `[ 翻译 | 问 AI | 复制 ]`，不误发请求；
 * - 点「翻译」走后端 low 档零思考极速语境翻译（不落库、不污染左侧对话、内存缓存秒出）。
 */
export const SelectionTranslatePopover = ({
  attachmentId,
  docName,
  target,
  onClose,
  onAskSelection,
}: {
  attachmentId: string
  docName: string
  target: SelectionTarget | null
  onClose: () => void
  onAskSelection: (payload: { text: string; pageNum: number; context: string }) => void
}) => {
  const [mode, setMode] = useState<PopoverMode>('actions')
  const [result, setResult] = useState('')
  const [error, setError] = useState<string | undefined>(undefined)

  const abortRef = useRef<AbortController | null>(null)
  const activeProviderId = useSettings((s) => s.activeProviderId)
  const activeModelId = useSettings((s) => s.activeModelId)

  // 每次选中新文本时重置为迷你按钮态，并中断上次未完成的速译请求
  useEffect(() => {
    abortRef.current?.abort()
    abortRef.current = null
    setMode('actions')
    setResult('')
    setError(undefined)
  }, [target])

  useEffect(() => {
    return () => {
      abortRef.current?.abort()
    }
  }, [])

  // 点击外部或按 Esc 关闭浮窗
  useEffect(() => {
    if (!target) return
    const onMouseDown = (e: MouseEvent) => {
      const el = e.target as HTMLElement | null
      if (el?.closest('.stepchat-pdf-popover')) return
      abortRef.current?.abort()
      onClose()
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        abortRef.current?.abort()
        onClose()
      }
    }
    window.addEventListener('mousedown', onMouseDown)
    window.addEventListener('keydown', onKeyDown)
    return () => {
      window.removeEventListener('mousedown', onMouseDown)
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [target, onClose])

  const handleRunQuickTranslate = useCallback(async () => {
    if (!target) return
    const { text, context, pageNum } = target
    const cacheKey = `${attachmentId}::${text.toLowerCase()}::${context.slice(0, 64).toLowerCase()}`
    const cached = quickTranslateCache.get(cacheKey)
    if (cached) {
      setMode('translated')
      setResult(cached)
      setError(undefined)
      return
    }

    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller

    setMode('translating')
    setResult('')
    setError(undefined)

    let accumulated = ''
    try {
      for await (const frame of backendApi.streamQuickTranslate(
        {
          text,
          context,
          docName,
          pageNum,
          providerId: activeProviderId,
          modelId: activeModelId,
        },
        controller.signal
      )) {
        if (controller.signal.aborted) return
        if (frame.event === 'delta' && typeof frame.data.text === 'string') {
          accumulated += frame.data.text
          setMode('translating')
          setResult(accumulated)
        } else if (frame.event === 'error') {
          setMode('error')
          setError(String(frame.data.message || '划词翻译失败'))
          return
        } else if (frame.event === 'done') {
          const finalText = (typeof frame.data.text === 'string' && frame.data.text) || accumulated
          if (finalText) setTranslateCache(cacheKey, finalText)
          setMode('translated')
          setResult(finalText || '（未返回译文）')
          return
        }
      }
      if (accumulated) {
        setTranslateCache(cacheKey, accumulated)
      }
      setMode('translated')
      setResult(accumulated || '（未返回译文）')
    } catch (err) {
      if (controller.signal.aborted) return
      setMode('error')
      setError(err instanceof Error ? err.message : '翻译请求失败')
    }
  }, [target, attachmentId, docName, activeProviderId, activeModelId])

  const popoverStyle = useMemo<React.CSSProperties | undefined>(() => {
    if (!target) return undefined
    const isCard = mode !== 'actions'
    const halfW = isCard ? 166 : 92
    const safeLeft = Math.max(halfW + 10, Math.min(window.innerWidth - halfW - 10, target.x))
    const safeTop = target.below
      ? Math.min(window.innerHeight - (isCard ? 240 : 52), target.y)
      : Math.max(isCard ? 220 : 56, target.y)
    return { left: safeLeft, top: safeTop }
  }, [target, mode])

  if (!target) return null

  return (
    <div
      className={clsx(
        'stepchat-pdf-popover',
        target.below ? 'is-below' : 'is-above',
        mode !== 'actions' && 'is-card'
      )}
      style={popoverStyle}
      onMouseDown={(e) => {
        e.stopPropagation()
        // 阻止点击浮窗按钮时浏览器清掉原文的选中高亮，同时不影响译文卡片内拖选复制
        if ((e.target as HTMLElement | null)?.closest('button')) {
          e.preventDefault()
        }
      }}
      onMouseUp={(e) => e.stopPropagation()}
      onDoubleClick={(e) => e.stopPropagation()}
    >
      {mode === 'actions' ? (
        <div className="stepchat-pdf-popover-actions">
          <button
            type="button"
            className="stepchat-pdf-pop-btn primary"
            onClick={() => void handleRunQuickTranslate()}
          >
            翻译
          </button>
          <span className="stepchat-pdf-pop-sep" />
          <button
            type="button"
            className="stepchat-pdf-pop-btn"
            onClick={() => {
              onAskSelection({
                text: target.text,
                pageNum: target.pageNum,
                context: target.context,
              })
              onClose()
            }}
          >
            问 AI
          </button>
          <span className="stepchat-pdf-pop-sep" />
          <button
            type="button"
            className="stepchat-pdf-pop-btn"
            onClick={() => {
              void navigator.clipboard.writeText(target.text).then(() => {
                showToast({ text: '已复制选中文本' })
              })
              onClose()
            }}
          >
            复制
          </button>
        </div>
      ) : (
        <div className="stepchat-pdf-popover-card">
          <div className="stepchat-pdf-popover-head">
            <span className="stepchat-pdf-popover-term" title={target.text}>
              {target.text.length > 42 ? `${target.text.slice(0, 42)}…` : target.text}
            </span>
            <span className="stepchat-pdf-popover-page">p.{target.pageNum}</span>
            <button
              type="button"
              className="stepchat-pdf-popover-close"
              aria-label="关闭译文气泡"
              onClick={() => {
                abortRef.current?.abort()
                onClose()
              }}
            >
              ×
            </button>
          </div>
          <div className="stepchat-pdf-popover-body">
            {mode === 'error' ? (
              <div className="stepchat-pdf-popover-err">{error}</div>
            ) : result ? (
              <div className="stepchat-pdf-popover-text">{renderQuickResult(result)}</div>
            ) : (
              <div className="stepchat-pdf-popover-loading">正在结合语境翻译…</div>
            )}
          </div>
          <div className="stepchat-pdf-popover-foot">
            {result ? (
              <button
                type="button"
                className="stepchat-pdf-pop-link"
                onClick={() => {
                  void navigator.clipboard.writeText(result).then(() => {
                    showToast({ text: '已复制译文' })
                  })
                }}
              >
                复制译文
              </button>
            ) : null}
            <button
              type="button"
              className="stepchat-pdf-pop-link primary"
              onClick={() => {
                onAskSelection({
                  text: target.text,
                  pageNum: target.pageNum,
                  context: target.context,
                })
                abortRef.current?.abort()
                onClose()
              }}
            >
              带入左侧追问 →
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
