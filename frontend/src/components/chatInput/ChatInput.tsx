import clsx from 'clsx'
import { memo, useCallback, useMemo, useRef } from 'react'
import {
  IconChevronDownOutline14,
  IconGlobeLanguageOutline14,
  IconLinkOutline16,
  IconPaperclipOutline16,
  IconSendOutline16,
  IconStopFill16,
  IconThinkOutline14,
} from '../base/icons.js'
import {
  getActiveModelInfo,
  setActiveModel,
  setReasoningEffort,
  setThinking,
  setWebSearch,
  useSettings,
} from '../../services/settings.js'
import { useIsMobile } from '../../app/viewport.js'
import {
  sendMessage,
  setSessionModel,
  stopReply,
  useChatStore,
} from '../../services/chat/store.js'
import {
  EMPTY_DRAFT,
  getDraft,
  isDraftReady,
  removeDraftAttachment,
  setDraftText,
  uploadDraftFiles,
  useDrafts,
} from '../../services/chat/drafts.js'
import { IconButton } from '../base/IconButton.js'
import { Menu } from '../base/Menu.js'
import { Tooltip } from '../base/Tooltip.js'
import { useZoteroPicker } from '../files/ZoteroPickerModal.js'
import { ensureApiKey } from '../settings/settingsDialogState.js'
import { DragMask, useFileDrop } from './DragMask.js'
import { showToast } from '../base/toastState.js'
import { ACCEPT } from '../../services/attachments.js'
import { DraftAttachments } from './DraftAttachments.js'
import { useTranslate } from '../../i18n/index.js'
import styles from './ChatInput.module.css'

const EFFORT_LABELS: Record<string, string> = {
  low: '低',
  medium: '中',
  high: '高',
  xhigh: '极高',
  max: '最大',
}

export const ChatInput = memo(function ChatInput({ sessionId }: { sessionId: string | null }) {
  return <Input key={sessionId === null ? 'new' : `session:${sessionId}`} sessionId={sessionId} />
})

const Input = ({ sessionId }: { sessionId: string | null }) => {
  const t = useTranslate()
  const draft = useDrafts((state) => state.drafts.get(sessionId) ?? EMPTY_DRAFT)
  const { text, attachments } = draft
  const setText = (value: string) => setDraftText(sessionId, value)
  const draftReady = isDraftReady(draft)
  const streaming = useChatStore(
    (state) => sessionId !== null && Object.hasOwn(state.streaming, sessionId)
  )
  const sessionProviderId = useChatStore((state) =>
    sessionId !== null ? state.sessionCache[sessionId]?.providerId : undefined
  )
  const sessionModelId = useChatStore((state) =>
    sessionId !== null ? state.sessionCache[sessionId]?.modelId : undefined
  )
  const thinking = useSettings((state) => state.thinking)
  const reasoningEffort = useSettings((state) => state.reasoningEffort)
  const webSearch = useSettings((state) => state.webSearch)
  const providers = useSettings((state) => state.providers)
  const activeProviderId = useSettings((state) => state.activeProviderId)
  const activeModelId = useSettings((state) => state.activeModelId)
  const isMobile = useIsMobile()
  const fileInputRef = useRef<HTMLInputElement>(null)
  const textareaRef = useRef<HTMLTextAreaElement>(null)

  const currentProviderId = sessionProviderId || activeProviderId
  const currentModelId = sessionModelId || activeModelId

  const { model: currentModel } = useMemo(
    () => getActiveModelInfo(providers, currentProviderId, currentModelId),
    [providers, currentProviderId, currentModelId]
  )

  const allModels = useMemo(() => {
    const items: Array<{ providerId: string; providerName: string; modelId: string; label: string }> = []
    for (const p of providers) {
      if (!p.enabled) continue
      for (const m of p.models) {
        items.push({
          providerId: p.id,
          providerName: p.name,
          modelId: m.modelId,
          label: m.displayName,
        })
      }
    }
    return items
  }, [providers])

  const acceptFiles = useCallback(
    async (files: File[]) => {
      if (files.length === 0) return
      const res = await uploadDraftFiles(sessionId, files)
      if (res.error) {
        showToast({ text: res.error, type: 'error' })
      } else if (res.uploaded.some((f) => f.deduplicated)) {
        showToast({ text: '检测到相同文件，已自动去重复用本地副本与解析结果' })
      }
    },
    [sessionId]
  )

  const openZoteroPicker = useZoteroPicker((s) => s.openPicker)

  const removeFile = useCallback(
    (id: string) => removeDraftAttachment(sessionId, id),
    [sessionId]
  )

  const dragging = useFileDrop((files) => void acceptFiles(files))
  const canSend = !streaming && draftReady

  const send = () => {
    if (!isDraftReady(getDraft(sessionId))) return
    if (!ensureApiKey()) return
    if (!sendMessage(sessionId)) return
    if (isMobile) {
      textareaRef.current?.blur()
    } else {
      textareaRef.current?.focus()
    }
  }

  const handleModelSwitch = (pid: string, mid: string) => {
    if (sessionId) {
      void setSessionModel(sessionId, pid, mid)
    }
    setActiveModel(pid, mid)
  }

  const efforts = currentModel?.reasoningEfforts ?? []
  const supportsReasoning = currentModel?.supportsReasoning ?? true
  const currentEffort = efforts.includes(reasoningEffort) ? reasoningEffort : (efforts[0] ?? 'medium')
  const currentModelLabel = currentModel?.displayName ?? currentModelId

  return (
    <div
      className={clsx(styles.wrapper, sessionId === null ? styles.home : styles.session)}
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          textareaRef.current?.focus({ preventScroll: true })
        }
      }}
    >
      <DraftAttachments items={attachments} onRemove={removeFile} />
      <div className={styles.textareaWrapper}>
        <textarea
          ref={textareaRef}
          className={styles.textarea}
          placeholder="给 StepChat 发送消息"
          rows={2}
          autoFocus={!isMobile}
          value={text}
          onChange={(event) => setText(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
              event.preventDefault()
              send()
            }
          }}
          onPaste={(event) => {
            const files = Array.from(event.clipboardData.files)
            if (files.length > 0) {
              event.preventDefault()
              void acceptFiles(files)
            }
          }}
        />
        <div className={styles.mirror} aria-hidden>
          {`${text}\n`}
        </div>
      </div>
      <div className={styles.functionRow}>
        <div className={styles.toggles}>
          {supportsReasoning ? (
            <Tooltip content={thinking ? '已开启深度思考（关闭后默认使用 high 档）' : '开启深度思考自定义档位（当前关闭态默认使用 high 档）'}>
              <button
                type="button"
                className={clsx(styles.toggle, thinking && styles.selected)}
                aria-pressed={thinking}
                onClick={() => setThinking(!thinking)}
              >
                <IconThinkOutline14 />
                <span className={styles.toggleLabel}>{t('thinkingSwitch')}</span>
              </button>
            </Tooltip>
          ) : null}

          {supportsReasoning && thinking && efforts.length > 0 ? (
            <Menu
              options={efforts.map((ef) => ({
                key: ef,
                label: `推理强度：${EFFORT_LABELS[ef] ?? ef} (${ef})`,
                active: ef === currentEffort,
                onSelect: () => setReasoningEffort(ef),
              }))}
            >
              {({ toggle }) => (
                <button
                  type="button"
                  className={clsx(styles.toggle, 'stepchat-pill-dropdown')}
                  onClick={toggle}
                  title="调整 Step 5 推理强度 (reasoning_effort)"
                >
                  <span>{EFFORT_LABELS[currentEffort] ?? currentEffort}</span>
                  <IconChevronDownOutline14 />
                </button>
              )}
            </Menu>
          ) : null}

          <Tooltip
            content={
              webSearch
                ? '已开启智能联网（默认按需自动联网检索与读取链接，点击可关闭）'
                : '已关闭联网搜索（纯离线对话，点击开启按需自动联网）'
            }
          >
            <button
              type="button"
              className={clsx(styles.toggle, webSearch && styles.selected)}
              aria-pressed={webSearch}
              onClick={() => setWebSearch(!webSearch)}
            >
              <IconGlobeLanguageOutline14 />
              <span className={styles.toggleLabel}>联网搜索</span>
            </button>
          </Tooltip>

          {allModels.length > 1 ? (
            <Menu
              options={allModels.map((item) => ({
                key: `${item.providerId}::${item.modelId}`,
                label: item.label,
                active: item.providerId === currentProviderId && item.modelId === currentModelId,
                onSelect: () => handleModelSwitch(item.providerId, item.modelId),
              }))}
            >
              {({ toggle }) => (
                <button
                  type="button"
                  className={clsx(styles.toggle, 'stepchat-pill-dropdown')}
                  onClick={toggle}
                  title="切换对话模型"
                >
                  <span className="stepchat-pill-model-name">{currentModelLabel}</span>
                  <IconChevronDownOutline14 />
                </button>
              )}
            </Menu>
          ) : null}
        </div>

        <div className={styles.right}>
          <IconButton
            size="m"
            tone="primary"
            icon={<IconLinkOutline16 />}
            tooltip="从 Zotero 文库快速引用论文（零复制，不改原库）"
            onClick={() => openZoteroPicker(sessionId)}
          />
          <IconButton
            size="m"
            tone="primary"
            icon={<IconPaperclipOutline16 />}
            tooltip="上传文件或图片（支持拖拽与粘贴，自动去重）"
            onClick={() => fileInputRef.current?.click()}
          />
          <input
            ref={fileInputRef}
            type="file"
            multiple
            hidden
            accept={ACCEPT}
            onChange={(event) => {
              void acceptFiles(Array.from(event.target.files ?? []))
              event.target.value = ''
            }}
          />
          {streaming && sessionId ? (
            <button
              type="button"
              className={styles.sendButton}
              aria-label={t('chatInputStopButtonTooltip')}
              onClick={() => void stopReply(sessionId)}
            >
              <IconStopFill16 />
            </button>
          ) : (
            <button
              type="button"
              className={clsx(styles.sendButton, !canSend && styles.disabled)}
              aria-label={t('send')}
              aria-disabled={!canSend}
              onClick={send}
            >
              <IconSendOutline16 />
            </button>
          )}
        </div>
      </div>
      {dragging ? <DragMask /> : null}
    </div>
  )
}
