import clsx from 'clsx'
import { memo, useState } from 'react'
import { useTranslate } from '../../i18n/index.js'
import {
  IconCheckOutline16,
  IconDataOutline16,
  IconDownloadOutline16,
  IconEditOutline16,
  IconEllipsisOutline16,
  IconLinkOutline16,
  IconTrashOutline16,
} from '../base/icons.js'
import {
  renameSession,
  selectSession,
  setSessionCategory,
  toggleArchiveSession,
  togglePinSession,
  useChatStore,
} from '../../services/chat/store.js'
import type { SessionSummary } from '../../services/chat/types.js'
import { IconButton } from '../base/IconButton.js'
import { Menu } from '../base/Menu.js'
import { showToast } from '../base/toastState.js'
import { closeMobileSider } from './mobileSiderState.js'
import styles from './SessionItem.module.css'

export const SessionItem = memo(function SessionItem({
  session,
  active,
  onDelete,
}: {
  session: SessionSummary
  active: boolean
  onDelete: () => void
}) {
  const t = useTranslate()
  const categories = useChatStore((s) => s.categories)
  const [editing, setEditing] = useState(false)
  const [pickingCat, setPickingCat] = useState(false)
  const displayTitle = session.title || t('untitledChat')

  if (editing) {
    const finish = (title: string) => {
      setEditing(false)
      if (title.trim() && title.trim() !== displayTitle) {
        void renameSession(session.id, title.trim())
      }
    }
    return (
      <input
        className={styles.renameInput}
        defaultValue={displayTitle}
        autoFocus
        onFocus={(event) => event.target.select()}
        onBlur={(event) => finish(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
            finish(event.currentTarget.value)
          } else if (event.key === 'Escape') {
            setEditing(false)
          }
        }}
      />
    )
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column' }}>
      <div
        className={clsx(styles.item, active && styles.active)}
        onClick={() => {
          selectSession(session.id)
          closeMobileSider()
        }}
      >
        <div className={styles.title} title={displayTitle}>
          {session.pinned ? '📌 ' : ''}
          {displayTitle}
        </div>
        <div className={styles.action} onClick={(event) => event.stopPropagation()}>
          <Menu
            options={[
              {
                key: 'pin',
                label: session.pinned ? '取消置顶' : '置顶对话',
                icon: <IconCheckOutline16 />,
                onSelect: () => {
                  void togglePinSession(session.id, !session.pinned)
                },
              },
              {
                key: 'rename',
                label: t('sessionItemMenuRenameOption'),
                icon: <IconEditOutline16 />,
                onSelect: () => setEditing(true),
              },
              {
                key: 'category',
                label: '设置分类',
                icon: <IconLinkOutline16 />,
                onSelect: () => setPickingCat((v) => !v),
              },
              {
                key: 'archive',
                label: session.archived ? '取消归档' : '归档对话',
                icon: <IconDataOutline16 />,
                onSelect: () => {
                  void toggleArchiveSession(session.id, !session.archived).then(() =>
                    showToast({ text: session.archived ? '已移出归档' : '已归档该对话' })
                  )
                },
              },
              {
                key: 'export-md',
                label: '导出 Markdown',
                icon: <IconDownloadOutline16 />,
                onSelect: () => {
                  window.open(`/api/sessions/${encodeURIComponent(session.id)}/export?format=md`, '_blank')
                },
              },
              {
                key: 'export-json',
                label: '导出 JSON',
                icon: <IconDownloadOutline16 />,
                onSelect: () => {
                  window.open(`/api/sessions/${encodeURIComponent(session.id)}/export?format=json`, '_blank')
                },
              },
              {
                key: 'delete',
                label: t('delete'),
                icon: <IconTrashOutline16 />,
                danger: true,
                onSelect: onDelete,
              },
            ]}
          >
            {({ toggle }) => (
              <IconButton icon={<IconEllipsisOutline16 />} aria-label={t('more')} onClick={toggle} />
            )}
          </Menu>
        </div>
      </div>
      {pickingCat ? (
        <div
          style={{ padding: '4px 8px 6px', display: 'flex', gap: 4, alignItems: 'center' }}
          onClick={(e) => e.stopPropagation()}
        >
          <select
            className="stepchat-sider-select"
            value={session.categoryId ?? ''}
            onChange={(e) => {
              const val = e.target.value || null
              void setSessionCategory(session.id, val)
              setPickingCat(false)
              showToast({ text: '已更新对话分类' })
            }}
          >
            <option value="">未分类</option>
            {categories.map((cat) => (
              <option key={cat.id} value={cat.id}>
                {cat.name}
              </option>
            ))}
          </select>
          <button
            type="button"
            className="stepchat-mini-link"
            onClick={() => setPickingCat(false)}
          >
            收起
          </button>
        </div>
      ) : null}
    </div>
  )
})
