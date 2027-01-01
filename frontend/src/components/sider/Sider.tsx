import clsx from 'clsx'
import { useEffect, useMemo, useRef, useState } from 'react'
import { useTranslate } from '../../i18n/index.js'
import {
  IconChevronDownOutline14,
  IconPanelLeftOutline16,
  IconSearchOutline16,
  IconSettingsOutline16,
  IconTrashOutline16,
  NewChatIcon,
} from '../base/icons.js'
import { setSiderCollapsed } from '../../services/settings.js'
import { groupSessions } from '../../services/chat/sessionGroups.js'
import {
  createCategory,
  newChat,
  removeCategory,
  removeSession,
  setActiveCategory,
  setSearchQuery,
  setShowArchived,
  useChatStore,
} from '../../services/chat/store.js'
import type { SessionSummary } from '../../services/chat/types.js'
import { Button } from '../base/Button.js'
import { IconButton } from '../base/IconButton.js'
import { Menu } from '../base/Menu.js'
import { Modal } from '../base/Modal.js'
import { showToast } from '../base/toastState.js'
import { openSettings } from '../settings/settingsDialogState.js'
import { closeMobileSider, useMobileSider } from './mobileSiderState.js'
import { SessionItem } from './SessionItem.js'
import styles from './Sider.module.css'

export const Sider = ({ mobile = false }: { mobile?: boolean }) => {
  const t = useTranslate()
  const sessions = useChatStore((state) => state.sessions)
  const categories = useChatStore((state) => state.categories)
  const activeId = useChatStore((state) => state.activeId)
  const searchQuery = useChatStore((state) => state.searchQuery)
  const activeCategoryId = useChatStore((state) => state.activeCategoryId)
  const showArchived = useChatStore((state) => state.showArchived)

  const [now, setNow] = useState(Date.now)
  const groups = useMemo(() => groupSessions(sessions, now, t), [sessions, now, t])
  const [deleting, setDeleting] = useState<SessionSummary | null>(null)
  const [deletePending, setDeletePending] = useState(false)
  const [addingCat, setAddingCat] = useState(false)
  const [newCatName, setNewCatName] = useState('')
  const searchRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout>
    const refresh = () => {
      clearTimeout(timer)
      const time = Date.now()
      setNow(time)
      const midnight = new Date(time).setHours(24, 0, 0, 0)
      timer = setTimeout(refresh, midnight - time)
    }
    refresh()
    return () => clearTimeout(timer)
  }, [])

  // 全局快捷键：Ctrl+K 聚焦搜索历史对话，Ctrl+Shift+O 新建对话
  useEffect(() => {
    if (mobile) return
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        searchRef.current?.focus()
        searchRef.current?.select()
      } else if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === 'o') {
        e.preventDefault()
        newChat()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [mobile])

  const handleCreateCategory = async () => {
    const trimmed = newCatName.trim()
    if (!trimmed) return
    try {
      const cat = await createCategory(trimmed)
      setNewCatName('')
      setAddingCat(false)
      setActiveCategory(cat.id)
      showToast({ text: `已创建分类「${trimmed}」` })
    } catch (err) {
      showToast({ text: err instanceof Error ? err.message : '创建分类失败', type: 'error' })
    }
  }

  const activeCategory = categories.find((c) => c.id === activeCategoryId)
  const filterLabel = showArchived ? '已归档对话' : activeCategory ? activeCategory.name : '全部对话'

  return (
    <div className={clsx(styles.sider, mobile && styles.mobile)}>
      <div className={styles.top}>
        <div className={styles.appName}>
          <img src="/favicon.svg" alt="" className={styles.appLogo} />
          <span>StepChat</span>
        </div>
        <IconButton
          size="m"
          icon={<IconPanelLeftOutline16 />}
          tooltip={t('collapseSiderbarButton')}
          tooltipPlacement="bottom"
          onClick={() => (mobile ? closeMobileSider() : setSiderCollapsed(true))}
        />
      </div>

      <button
        type="button"
        className={styles.newChat}
        onClick={() => {
          newChat()
          closeMobileSider()
        }}
      >
        <span className={styles.newChatIcon}>
          <NewChatIcon />
        </span>
        {t('newChat')}
      </button>

      {/* 极简搜索与单行两级分类筛选 */}
      <div className="stepchat-sider-controls">
        <div className="stepchat-sider-search">
          <IconSearchOutline16 />
          <input
            ref={searchRef}
            type="search"
            value={searchQuery}
            placeholder="搜索历史或论文 (Ctrl+K)"
            aria-label="搜索历史对话"
            onChange={(e) => setSearchQuery(e.target.value)}
          />
        </div>

        <div className="stepchat-sider-filter-row">
          <Menu
            options={[
              {
                key: 'all',
                label: '全部对话',
                active: !activeCategoryId && !showArchived,
                onSelect: () => setActiveCategory(null),
              },
              ...categories.map((cat) => ({
                key: cat.id,
                label: cat.sessionCount > 0 ? `${cat.name} (${cat.sessionCount})` : cat.name,
                active: activeCategoryId === cat.id && !showArchived,
                onSelect: () => setActiveCategory(cat.id),
              })),
              {
                key: 'archived',
                label: '已归档对话',
                active: showArchived,
                onSelect: () => setShowArchived(true),
              },
              ...(activeCategory
                ? [
                    {
                      key: 'delete-active-cat',
                      label: `删除当前分类「${activeCategory.name}」`,
                      icon: <IconTrashOutline16 />,
                      danger: true,
                      onSelect: () => {
                        if (
                          window.confirm(
                            `确定删除分类「${activeCategory.name}」吗？（对话不会被删除，将回到未分类）`
                          )
                        ) {
                          void removeCategory(activeCategory.id)
                        }
                      },
                    },
                  ]
                : []),
            ]}
          >
            {({ toggle }) => (
              <button
                type="button"
                className={clsx(
                  'stepchat-filter-trigger',
                  (activeCategoryId || showArchived) && 'active'
                )}
                onClick={toggle}
                title="按科研分类或归档筛选对话"
              >
                <span className="stepchat-filter-label">{filterLabel}</span>
                <IconChevronDownOutline14 />
              </button>
            )}
          </Menu>

          <button
            type="button"
            className="stepchat-filter-add"
            onClick={() => setAddingCat((v) => !v)}
            title="新建自定义分类"
          >
            + 分类
          </button>
        </div>

        {addingCat ? (
          <div className="stepchat-new-cat-row">
            <input
              type="text"
              value={newCatName}
              placeholder="输入新分类名..."
              autoFocus
              onChange={(e) => setNewCatName(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') void handleCreateCategory()
                if (e.key === 'Escape') setAddingCat(false)
              }}
            />
            <button type="button" onClick={() => void handleCreateCategory()}>
              添加
            </button>
          </div>
        ) : null}
      </div>

      <div className={clsx(styles.listWrap, 'stepchat-sider-list-wrap')}>
        <div className={styles.list}>
          {groups.length === 0 ? (
            <div className="stepchat-empty-list">
              {searchQuery
                ? '未找到匹配的对话或论文'
                : showArchived
                  ? '暂无已归档对话'
                  : '暂无历史对话'}
            </div>
          ) : (
            groups.map((group) => (
              <div key={group.key} className={styles.section}>
                <div className={styles.sectionHeader}>{group.label}</div>
                {group.sessions.map((session) => (
                  <SessionItem
                    key={session.id}
                    session={session}
                    active={session.id === activeId}
                    onDelete={() => setDeleting(session)}
                  />
                ))}
              </div>
            ))
          )}
        </div>
      </div>

      <div className={styles.bottom}>
        <button type="button" className={styles.settings} onClick={() => openSettings('general')}>
          <span className={styles.settingsIcon}>
            <IconSettingsOutline16 />
          </span>
          <span className={styles.settingsLabel}>{t('settings')}</span>
        </button>
      </div>

      {deleting ? (
        <Modal
          title={t('deleteSessionModalContentTitle')}
          onClose={() => {
            if (!deletePending) setDeleting(null)
          }}
          footer={
            <>
              <Button variant="outlined" disabled={deletePending} onClick={() => setDeleting(null)}>
                {t('cancel')}
              </Button>
              <Button
                variant="danger"
                disabled={deletePending}
                onClick={async () => {
                  setDeletePending(true)
                  try {
                    if (await removeSession(deleting.id)) {
                      setDeleting(null)
                      showToast({ text: '已删除该对话' })
                    } else {
                      showToast({ key: 'sessionDeleteFailed', type: 'error' })
                    }
                  } finally {
                    setDeletePending(false)
                  }
                }}
              >
                {t('delete')}
              </Button>
            </>
          }
        >
          确定删除对话「{deleting.title || t('untitledChat')}」吗？其他对话共享的附件与本地只读引用文件不会被删除。
        </Modal>
      ) : null}
    </div>
  )
}

export const MobileSider = () => {
  const open = useMobileSider((state) => state.open)
  if (!open) return null
  return (
    <>
      <div className={styles.drawerMask} onClick={closeMobileSider} />
      <div className={styles.drawer}>
        <Sider mobile />
      </div>
    </>
  )
}
