import { memo, useEffect, useMemo, useRef, useState } from 'react'
import { ensureKatex, type Katex } from '../../services/markdown/katex.js'
import { copyText } from '../../utils/clipboard.js'
import { showToast } from '../base/toastState.js'

const KATEX_WRAPPER = {
  inline: ['<span class="katex">', '</span>'],
  display: ['<span class="katex-display"><span class="katex">', '</span></span>'],
} as const

type MathHtmlResult = {
  html: string
  renderMode: 'katex' | 'fallback'
}

const noop = () => {}

// 模块级 KaTeX 渲染结果 LRU 缓存（上限 500 条），避免切换对话/折叠展开/重渲染时重复编译相同公式
const KATEX_CACHE_LIMIT = 500
const katexHtmlCache = new Map<string, string>()

const getCachedKatexHtml = (key: string): string | undefined => {
  const hit = katexHtmlCache.get(key)
  if (hit !== undefined) {
    katexHtmlCache.delete(key)
    katexHtmlCache.set(key, hit)
  }
  return hit
}

const setCachedKatexHtml = (key: string, html: string) => {
  if (katexHtmlCache.size >= KATEX_CACHE_LIMIT) {
    const oldest = katexHtmlCache.keys().next().value
    if (oldest !== undefined) katexHtmlCache.delete(oldest)
  }
  katexHtmlCache.set(key, html)
}

/** KaTeX 渲染公式；出错时保留上次成功的结果（流式中公式未写完），没有则展示原文 */
const useMathHtml = (input: string, isInline: boolean): MathHtmlResult => {
  const previousResultRef = useRef<MathHtmlResult | null>(null)
  const katexRef = useRef(ensureKatex())
  const [katex, setKatex] = useState<Katex | null>(
    katexRef.current instanceof Promise ? null : katexRef.current
  )

  useEffect(() => {
    if (katexRef.current instanceof Promise) {
      katexRef.current.then(setKatex, noop)
    }
  }, [])

  return useMemo((): MathHtmlResult => {
    const cacheKey = `${isInline ? 'i' : 'd'}:${input}`
    const cached = getCachedKatexHtml(cacheKey)
    if (cached !== undefined) {
      const result = { html: cached, renderMode: 'katex' } as const
      previousResultRef.current = result
      return result
    }
    if (!katex) {
      return { html: input, renderMode: 'fallback' }
    }
    try {
      const [prefix, suffix] = KATEX_WRAPPER[isInline ? 'inline' : 'display']
      const html = katex
        .renderToString(input, { throwOnError: true, strict: false, displayMode: !isInline })
        .slice(prefix.length, -suffix.length)
      setCachedKatexHtml(cacheKey, html)
      const result = { html, renderMode: 'katex' } as const
      previousResultRef.current = result
      return result
    } catch {
      return previousResultRef.current ?? { html: input, renderMode: 'fallback' }
    }
  }, [input, isInline, katex])
}

const handleCopyLatex = async (latex: string) => {
  if (await copyText(latex)) {
    showToast({ text: '已复制 LaTeX 公式源码' })
  }
}

export const MathBlock = memo(function MathBlock({ value }: { value: string }) {
  const { html, renderMode } = useMathHtml(value, false)
  if (renderMode === 'fallback') {
    return <p className="ds-markdown-paragraph">{html}</p>
  }
  return (
    <span
      className="katex-display ds-markdown-math stepchat-math-copyable"
      title="点击复制原始 LaTeX 代码"
      onClick={() => void handleCopyLatex(`$$\n${value}\n$$`)}
    >
      <span className="katex" dangerouslySetInnerHTML={{ __html: html }}></span>
      <span className="stepchat-math-copy-hint">复制 LaTeX</span>
    </span>
  )
})

export const InlineMath = memo(function InlineMath({ value }: { value: string }) {
  const { html, renderMode } = useMathHtml(value, true)
  if (renderMode === 'fallback') {
    return html
  }
  return (
    <span
      className="katex stepchat-inline-math-copyable"
      title="双击复制原始 LaTeX 代码"
      onDoubleClick={(e) => {
        e.stopPropagation()
        void handleCopyLatex(`$${value}$`)
      }}
      dangerouslySetInnerHTML={{ __html: html }}
    ></span>
  )
})
