import { useTranslate } from '../../i18n/index.js'
import clsx from 'clsx'
import { memo, useCallback, useState, type MouseEvent as ReactMouseEvent } from 'react'
import {
  IconChevronDownOutline14,
  IconChevronRightOutline14,
  IconGlobeLanguageOutline14,
  IconLoadingOutline16,
  IconRefreshOutline16,
  IconRightUpOutline14,
  IconWarningOutline16,
} from '../base/icons.js'
import { describeReply } from '../../services/chat/describe.js'
import { regenerateReply } from '../../services/chat/store.js'
import type { SearchBlock } from '../../services/backend.js'
import type { AssistantMessage as AssistantMessageType, FileAttachment } from '../../services/chat/types.js'
import type { Source } from '../../services/chat/view.js'
import { extractLeftParagraphSyncTarget } from '../../services/pdfSync.js'
import { useSettings } from '../../services/settings.js'
import { useFilePreview } from '../files/FilePreviewModal.js'
import { openSettings } from '../settings/settingsDialogState.js'
import { IconButton } from '../base/IconButton.js'
import { Markdown } from '../markdown/Markdown.js'
import { CopyButton } from './CopyButton.js'
import { ReplyArea } from './ReplyArea.js'
import { useReplyView } from './useReplyView.js'
import {
  BranchSwitcher,
  type MessageVersions,
  type SelectMessageVersion,
} from './BranchSwitcher.js'
import styles from './AssistantMessage.module.css'

const WebSearchCard = ({
  searches,
  sources,
}: {
  searches: SearchBlock[]
  sources: Source[]
}) => {
  const [open, setOpen] = useState(false)
  if (searches.length === 0) return null

  const activeSearch = searches.find((s) => s.status === 'searching')
  const failedSearches = searches.filter((s) => s.status === 'error')
  const isSearching = Boolean(activeSearch)

  let summaryText = ''
  if (activeSearch) {
    summaryText =
      activeSearch.tool === 'fetch_webpage'
        ? `正在读取网页 ${activeSearch.query || activeSearch.url || ''}…`
        : `正在联网搜索「${activeSearch.query || '相关资料'}」…`
  } else if (sources.length > 0) {
    summaryText = `已联网检索 · 参考 ${sources.length} 条网页来源`
  } else if (failedSearches.length > 0) {
    summaryText = `联网检索未获取到结果（${failedSearches[0].error || '请稍后重试'}）`
  } else {
    summaryText = `已执行 ${searches.length} 次联网检索`
  }

  return (
    <div className="stepchat-websearch">
      <button
        type="button"
        className="stepchat-websearch-header"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
      >
        <span className={clsx('stepchat-websearch-icon', isSearching && 'spinning')}>
          {isSearching ? <IconLoadingOutline16 /> : <IconGlobeLanguageOutline14 />}
        </span>
        <span className="stepchat-websearch-title">{summaryText}</span>
        {open ? <IconChevronDownOutline14 /> : <IconChevronRightOutline14 />}
      </button>

      {open ? (
        <div className="stepchat-websearch-body">
          <div className="stepchat-websearch-queries">
            {searches.map((s) => (
              <span
                key={s.id}
                className={clsx(
                  'stepchat-websearch-query-pill',
                  s.status === 'error' && 'is-error'
                )}
                title={s.error || s.query}
              >
                {s.tool === 'fetch_webpage' ? '读取网页：' : '搜索：'}
                {s.query || s.url || '未知'}
                {s.status === 'searching' ? '…' : ''}
              </span>
            ))}
          </div>

          {sources.length > 0 ? (
            <div className="stepchat-websearch-sources">
              {sources.map((src) => (
                <a
                  key={`${src.index}-${src.url}`}
                  href={src.url || '#'}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="stepchat-websearch-source"
                >
                  <span className="stepchat-websearch-source-idx">{src.index}</span>
                  <div className="stepchat-websearch-source-main">
                    <div className="stepchat-websearch-source-title">
                      <span>{src.title}</span>
                      <IconRightUpOutline14 />
                    </div>
                    {src.siteName ? (
                      <div className="stepchat-websearch-source-meta">
                        {src.siteName}
                        {src.publishedAt ? ` · ${src.publishedAt}` : ''}
                      </div>
                    ) : null}
                    {src.snippet ? (
                      <div className="stepchat-websearch-source-snippet">{src.snippet}</div>
                    ) : null}
                  </div>
                </a>
              ))}
            </div>
          ) : failedSearches.length > 0 ? (
            <div className="stepchat-websearch-empty">
              {failedSearches.map((f) => f.error).filter(Boolean).join('；') || '未检索到相关网页'}
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  )
}

export const AssistantMessage = memo(function AssistantMessage({
  sessionId,
  message,
  isLast,
  streaming,
  busy,
  docFiles,
  versions,
  onSelectVersion,
}: {
  sessionId: string
  message: AssistantMessageType
  isLast: boolean
  streaming: boolean
  busy: boolean
  docFiles: FileAttachment[]
  versions: MessageVersions
  onSelectVersion: SelectMessageVersion
}) {
  const t = useTranslate()
  const view = useReplyView(message, streaming)
  const consoleUrl = useSettings((s) => s.stepPlanConsoleUrl)

  const notice = streaming ? null : describeReply(message)
  const answer = view.answer
  const responseText = answer?.text ?? ''
  const copyText = responseText || notice?.text
  const waiting =
    streaming &&
    view.steps.length === 0 &&
    view.searches.length === 0 &&
    !view.answer &&
    !message.thinking

  // 仅当右侧 PDF 分屏已打开时响应双击联动：将左侧译文段精准定位高亮到右侧对应英文段落
  const handleDoubleClickSync = useCallback((e: ReactMouseEvent<HTMLDivElement>) => {
    const target = e.target as HTMLElement | null
    if (!target) return
    if (target.closest('button, a, pre, code, input, textarea')) return

    const preview = useFilePreview.getState()
    const activePdf = preview.attachment
    if (!activePdf || !activePdf.name.toLowerCase().endsWith('.pdf')) return

    const markdownRoot = target.closest<HTMLElement>('.ds-assistant-message-main-content')
    if (!markdownRoot) return

    const syncTarget = extractLeftParagraphSyncTarget(
      target,
      markdownRoot,
      activePdf.id,
      preview.currentPage
    )
    if (!syncTarget) return

    preview.locateFromLeft({
      fileId: syncTarget.fileId,
      pageNum: syncTarget.pageNum,
      allowNeighborPages: !syncTarget.hasExplicitPage,
      anchors: syncTarget.anchors,
      relativeIndex: syncTarget.relativeIndex,
      globalRatio: syncTarget.globalRatio,
      sourceSnippet: syncTarget.snippet,
    })
  }, [])

  return (
    <div
      className={clsx(styles.message, 'stepchat-msg-item')}
      onDoubleClick={handleDoubleClickSync}
    >
      <WebSearchCard searches={view.searches} sources={view.searchResults} />
      <ReplyArea
        message={message}
        view={view}
        streaming={streaming}
        hasResponse={!!responseText}
      />
      {answer ? (
        <Markdown
          className="ds-assistant-message-main-content"
          content={answer.markdown}
          loading={streaming}
          cacheKey={message.id}
          disableLink={false}
          docFiles={docFiles}
        />
      ) : null}
      {waiting ? (
        <div className={styles.waiting}>
          {[0, 1, 2].map((index) => (
            <span key={index} className={styles.waitingDot} />
          ))}
        </div>
      ) : null}
      {notice ? (
        <div className={styles.notice}>
          <IconWarningOutline16 />
          <span>
            {notice.text}
            {notice.action === 'apiKey' ? (
              <>
                {' '}
                <button
                  type="button"
                  className={styles.noticeAction}
                  onClick={() => openSettings('models')}
                >
                  配置 API Key / 模型
                </button>
              </>
            ) : null}
            {notice.action === 'topUp' ? (
              <>
                {' '}
                <a
                  className={styles.noticeAction}
                  href={consoleUrl}
                  target="_blank"
                  rel="noreferrer"
                >
                  查看 Step Plan 额度
                </a>
              </>
            ) : null}
          </span>
        </div>
      ) : null}
      {streaming ? null : (
        <div className={styles.bottom}>
          <BranchSwitcher versions={versions} disabled={busy} onSelect={onSelectVersion} />
          <div className={clsx(styles.actions, isLast && styles.alwaysShow)}>
            {copyText ? <CopyButton text={copyText} /> : null}
            <IconButton
              icon={<IconRefreshOutline16 />}
              tooltip={t('regenerate')}
              tooltipPlacement="bottom"
              disabled={busy}
              onClick={() => regenerateReply(sessionId, message.id)}
            />
          </div>
          {message.usage ? (
            <span
              className={clsx('stepchat-usage-badge', styles.actions, isLast && styles.alwaysShow)}
              title={`模型 ${message.modelId ?? ''} · 输入 ${message.usage.promptTokens.toLocaleString()} / 输出 ${message.usage.completionTokens.toLocaleString()}${message.usage.cachedTokens > 0 ? ` / 缓存 ${message.usage.cachedTokens.toLocaleString()}` : ''}${message.usage.estimated ? '（本地估算）' : '（API 真实返回）'}`}
            >
              {message.modelId ? `${message.modelId} · ` : ''}
              {message.usage.promptTokens.toLocaleString()} / {message.usage.completionTokens.toLocaleString()}
              {message.usage.estimated ? ' 估' : ''}
            </span>
          ) : null}
        </div>
      )}
    </div>
  )
})
