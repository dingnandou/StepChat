import clsx from 'clsx'
import { useMemo, useState } from 'react'
import { useIsMobile } from '../../app/viewport.js'
import { useTranslate } from '../../i18n/index.js'
import {
  setMaxHistoryRounds,
  summarizeSession,
  useChatStore,
} from '../../services/chat/store.js'
import type { FileAttachment, Session } from '../../services/chat/types.js'
import {
  IconBrowseOutline16,
  IconChevronDownOutline14,
  IconDownloadOutline16,
} from '../base/icons.js'
import { Menu } from '../base/Menu.js'
import { ChatInput } from '../chatInput/ChatInput.js'
import { useFilePreview } from '../files/FilePreviewModal.js'
import { MessageList } from '../messages/MessageList.js'
import { showToast } from '../base/toastState.js'
import { MobileHeader } from './MobileHeader.js'
import styles from './SessionView.module.css'

const formatDocMenuLabel = (file: FileAttachment) => {
  const base = file.name.replace(/\.pdf$/i, '')
  const clipped = base.length > 40 ? `${base.slice(0, 40)}…` : base
  const pages = file.pageCount > 0 ? ` (${file.pageCount}页)` : ''
  return `${clipped}${pages}`
}

const formatCtxK = (tokens: number) =>
  tokens >= 1000000
    ? `${(tokens / 1000000).toFixed(tokens % 1000000 === 0 ? 0 : 1)}M`
    : tokens >= 1000
      ? `${Math.round(tokens / 1000)}k`
      : String(tokens)

export const SessionView = ({
  session,
  streaming,
  siderCollapsed,
}: {
  session: Session
  streaming: boolean
  siderCollapsed: boolean
}) => {
  const t = useTranslate()
  const isMobile = useIsMobile()
  const ctx = useChatStore((s) => s.contextInfo[session.id])
  const maxHistoryRounds = useChatStore((s) => s.maxHistoryRounds)
  const previewAttachment = useFilePreview((s) => s.attachment)
  const openPreview = useFilePreview((s) => s.open)
  const closePreview = useFilePreview((s) => s.close)
  const [summarizing, setSummarizing] = useState(false)
  const title = session.title || t('untitledChat')

  // 提取当前对话内出现过的所有文档/PDF（按最近提及倒序去重，方便重开对话一步分屏）
  const sessionDocs = useMemo(() => {
    const seen = new Set<string>()
    const list: FileAttachment[] = []
    for (let i = session.messages.length - 1; i >= 0; i -= 1) {
      const m = session.messages[i]
      if (m.role === 'user' && m.files.length > 0) {
        for (let j = m.files.length - 1; j >= 0; j -= 1) {
          const f = m.files[j]
          if (!f.isImage && !seen.has(f.id)) {
            seen.add(f.id)
            list.push(f)
          }
        }
      }
    }
    return list
  }, [session.messages])

  const previewBelongsToSession = Boolean(
    previewAttachment && sessionDocs.some((f) => f.id === previewAttachment.id)
  )

  const handleSummarize = async () => {
    setSummarizing(true)
    try {
      await summarizeSession(session.id)
      showToast({ text: '已生成对话压缩摘要（本地完整历史消息完整保留）' })
    } catch (err) {
      showToast({ text: err instanceof Error ? err.message : '生成摘要失败', type: 'error' })
    } finally {
      setSummarizing(false)
    }
  }

  return (
    <div className={styles.view}>
      {isMobile ? (
        <MobileHeader title={title} />
      ) : (
        <div className={styles.header}>
          <div className={clsx(styles.title, siderCollapsed && styles.withCollapsedSider)}>
            {title}
          </div>
          <div className="stepchat-header-meta">
            {sessionDocs.length === 1 ? (
              <button
                type="button"
                className={clsx('stepchat-header-trigger', previewBelongsToSession && 'active')}
                onClick={() => {
                  if (previewAttachment?.id === sessionDocs[0].id) {
                    closePreview()
                  } else {
                    openPreview(sessionDocs[0], 1)
                  }
                }}
                title={
                  previewAttachment?.id === sessionDocs[0].id
                    ? `关闭右侧分屏：${sessionDocs[0].name}`
                    : `在右侧分屏打开：${sessionDocs[0].name}`
                }
              >
                <IconBrowseOutline16 />
                <span>PDF 分屏</span>
              </button>
            ) : sessionDocs.length > 1 ? (
              <Menu
                options={[
                  ...sessionDocs.map((doc) => ({
                    key: doc.id,
                    label: formatDocMenuLabel(doc),
                    active: previewAttachment?.id === doc.id,
                    onSelect: () => openPreview(doc, 1),
                  })),
                  ...(previewAttachment
                    ? [
                        {
                          key: '__close_preview__',
                          label: '关闭右侧分屏',
                          onSelect: () => closePreview(),
                        },
                      ]
                    : []),
                ]}
              >
                {({ toggle }) => (
                  <button
                    type="button"
                    className={clsx('stepchat-header-trigger', previewBelongsToSession && 'active')}
                    onClick={toggle}
                    title="快速选择本对话中的论文并在右侧分屏打开"
                  >
                    <IconBrowseOutline16 />
                    <span>文献 ({sessionDocs.length})</span>
                    <IconChevronDownOutline14 />
                  </button>
                )}
              </Menu>
            ) : null}

            <Menu
              options={[
                {
                  key: 'rounds-auto',
                  label: '上下文：自动智能裁剪',
                  active: maxHistoryRounds === null,
                  onSelect: () => setMaxHistoryRounds(null),
                },
                {
                  key: 'rounds-12',
                  label: '仅携带最近 12 轮历史',
                  active: maxHistoryRounds === 12,
                  onSelect: () => setMaxHistoryRounds(12),
                },
                {
                  key: 'rounds-6',
                  label: '仅携带最近 6 轮历史',
                  active: maxHistoryRounds === 6,
                  onSelect: () => setMaxHistoryRounds(6),
                },
                {
                  key: 'rounds-0',
                  label: '仅发送当前轮（无历史）',
                  active: maxHistoryRounds === 0,
                  onSelect: () => setMaxHistoryRounds(0),
                },
                ...(ctx && ctx.visibleMessageCount >= 6
                  ? [
                      {
                        key: 'summarize',
                        label: summarizing
                          ? '正在生成压缩摘要...'
                          : ctx.hasSummary
                            ? '更新对话压缩摘要'
                            : '生成对话压缩摘要（不删原记录）',
                        disabled: summarizing || streaming,
                        onSelect: () => void handleSummarize(),
                      },
                    ]
                  : []),
                {
                  key: 'export-md',
                  label: '导出本对话为 Markdown',
                  icon: <IconDownloadOutline16 />,
                  onSelect: () => {
                    window.open(
                      `/api/sessions/${encodeURIComponent(session.id)}/export?format=md`,
                      '_blank'
                    )
                  },
                },
                {
                  key: 'export-json',
                  label: '导出本对话为 JSON',
                  icon: <IconDownloadOutline16 />,
                  onSelect: () => {
                    window.open(
                      `/api/sessions/${encodeURIComponent(session.id)}/export?format=json`,
                      '_blank'
                    )
                  },
                },
              ]}
            >
              {({ toggle }) => (
                <button
                  type="button"
                  className={clsx('stepchat-header-trigger', ctx?.warning && 'warning')}
                  onClick={toggle}
                  title="上下文窗口管理与对话导出（本地原始历史始终完整保留）"
                >
                  <span>
                    {ctx
                      ? `~${formatCtxK(ctx.estimatedTokens)} / ${formatCtxK(ctx.contextWindow)}`
                      : '对话选项'}
                  </span>
                  <IconChevronDownOutline14 />
                </button>
              )}
            </Menu>
          </div>
        </div>
      )}
      <MessageList
        session={session}
        streaming={streaming}
        footer={
          <div className={clsx(styles.inputContainer, 'stepchat-input-dock')}>
            <ChatInput sessionId={session.id} />
            <div className={styles.caveat}>{t('contentCaveat')}</div>
          </div>
        }
      />
    </div>
  )
}
