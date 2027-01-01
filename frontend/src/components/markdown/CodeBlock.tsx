import { useTranslate } from '../../i18n/index.js'
import { memo, useEffect, useMemo, useReducer, useState } from 'react'
import Prism from 'prismjs'
import {
  getHighlightLang,
  isHighlightLoaded,
  loadHighlight,
} from '../../services/markdown/highlight.js'
import { IconCheckOutline16, IconCopyOutline16, IconDownloadOutline16 } from '../base/icons.js'
import { showToast } from '../base/toastState.js'
import { copyText } from '../../utils/clipboard.js'
import { MermaidDiagram } from './MermaidDiagram.js'
import styles from './CodeBlock.module.css'

const EXT_BY_LANG: Record<string, string> = {
  python: 'py',
  py: 'py',
  matlab: 'm',
  m: 'm',
  c: 'c',
  cpp: 'cpp',
  'c++': 'cpp',
  javascript: 'js',
  js: 'js',
  typescript: 'ts',
  ts: 'ts',
  html: 'html',
  css: 'css',
  bash: 'sh',
  shell: 'sh',
  sh: 'sh',
  powershell: 'ps1',
  ps1: 'ps1',
  latex: 'tex',
  tex: 'tex',
  verilog: 'v',
  sv: 'sv',
  json: 'json',
  yaml: 'yaml',
  yml: 'yml',
  sql: 'sql',
  mermaid: 'mmd',
}

const downloadCodeFile = (code: string, infostring: string) => {
  const key = infostring.trim().toLowerCase()
  const ext = EXT_BY_LANG[key] ?? 'txt'
  const blob = new Blob([code], { type: 'text/plain;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `stepchat-snippet.${ext}`
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 5000)
}

/** 代码块标题栏：语言名、折叠长代码、保存文件、复制 */
const CodeInfoRow = ({
  code,
  infostring,
  showDiagram,
  onToggleDiagram,
  isLong,
  collapsed,
  onToggleCollapse,
}: {
  code: string
  infostring: string
  showDiagram: boolean
  onToggleDiagram?: () => void
  isLong: boolean
  collapsed: boolean
  onToggleCollapse: () => void
}) => {
  const t = useTranslate()
  const [copied, setCopied] = useState(false)
  return (
    <div className={styles.container}>
      {onToggleDiagram ? (
        <div className="md-code-block-switch" aria-label={t('mermaidSwitchLabel')}>
          <button
            type="button"
            className={styles.button}
            aria-pressed={showDiagram}
            onClick={() => !showDiagram && onToggleDiagram()}
          >
            {t('mermaidDiagram')}
          </button>
          <button
            type="button"
            className={styles.button}
            aria-pressed={!showDiagram}
            onClick={() => showDiagram && onToggleDiagram()}
          >
            {t('mermaidCode')}
          </button>
        </div>
      ) : (
        <span className={styles.name}>{infostring || 'text'}</span>
      )}
      <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
        {isLong && !(onToggleDiagram && showDiagram) ? (
          <button type="button" className={styles.button} onClick={onToggleCollapse}>
            <span>{collapsed ? '展开代码' : '折叠代码'}</span>
          </button>
        ) : null}
        <button
          type="button"
          className={styles.button}
          title="保存为本地代码文件"
          onClick={() => downloadCodeFile(code, infostring)}
        >
          <IconDownloadOutline16 />
          <span>保存</span>
        </button>
        <button
          type="button"
          className={styles.button}
          onClick={async () => {
            if (!(await copyText(code))) {
              showToast({ key: 'copyFailed' })
              return
            }
            setCopied(true)
            setTimeout(() => setCopied(false), 1500)
          }}
        >
          {copied ? <IconCheckOutline16 /> : <IconCopyOutline16 />}
          <span>{t(copied ? 'copied' : 'copy')}</span>
        </button>
      </div>
    </div>
  )
}

export const CodeBlock = memo(function CodeBlock({
  code,
  infostring,
  loading = false,
}: {
  code: string
  infostring: string
  loading?: boolean
}) {
  const isMermaid = infostring.trim().toLowerCase() === 'mermaid'
  const [showDiagram, setShowDiagram] = useState(true)
  const lineCount = useMemo(() => code.split('\n').length, [code])
  const isLong = lineCount > 36
  const [collapsed, setCollapsed] = useState(false)

  const rerender = useReducer((n: number) => n + 1, 0)[1]
  const lang = getHighlightLang(infostring)
  const loaded = lang !== null && isHighlightLoaded(lang)

  useEffect(() => {
    if (lang === null || loaded) return
    let unmounted = false
    loadHighlight(lang).then(() => {
      if (!unmounted) rerender()
    })
    return () => {
      unmounted = true
    }
  }, [lang, loaded, rerender])

  const renderedHtml = useMemo(() => {
    const name = lang !== null && loaded ? lang : 'plaintext'
    const grammar = Prism.languages[name] ?? Prism.languages.plaintext
    return Prism.highlight(code, grammar, name)
  }, [code, lang, loaded])

  return (
    <div className="md-code-block">
      <div className="md-code-block-banner">
        <CodeInfoRow
          code={code}
          infostring={infostring}
          showDiagram={showDiagram}
          onToggleDiagram={isMermaid ? () => setShowDiagram((show) => !show) : undefined}
          isLong={isLong}
          collapsed={collapsed}
          onToggleCollapse={() => setCollapsed((v) => !v)}
        />
      </div>
      {isMermaid && showDiagram ? (
        <MermaidDiagram code={code} loading={loading} />
      ) : (
        <pre
          className={collapsed ? 'stepchat-code-collapsed' : undefined}
          dangerouslySetInnerHTML={{ __html: renderedHtml }}
        ></pre>
      )}
    </div>
  )
})
