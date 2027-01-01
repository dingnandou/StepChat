import clsx from 'clsx'
import { useCallback, useEffect, useState } from 'react'
import { create } from 'zustand'
import { formatSize } from '../../services/attachments.js'
import {
  backendApi,
  type ZoteroCollection,
  type ZoteroItem,
  type ZoteroStatus,
} from '../../services/backend.js'
import { linkLocalDraftFiles, linkZoteroDraftItems } from '../../services/chat/drafts.js'
import { patchAppSettings } from '../../services/settings.js'
import { Button } from '../base/Button.js'
import { IconRefreshOutline16, IconSearchOutline16 } from '../base/icons.js'
import { Modal } from '../base/Modal.js'
import { showToast } from '../base/toastState.js'

type ZoteroPickerState = {
  open: boolean
  sessionId: string | null
  openPicker: (sessionId: string | null) => void
  closePicker: () => void
}

export const useZoteroPicker = create<ZoteroPickerState>((set) => ({
  open: false,
  sessionId: null,
  openPicker: (sessionId) => set({ open: true, sessionId }),
  closePicker: () => set({ open: false }),
}))

export const ZoteroPickerModal = () => {
  const open = useZoteroPicker((s) => s.open)
  return open ? <ZoteroPickerContent /> : null
}

const ZoteroPickerContent = () => {
  const sessionId = useZoteroPicker((s) => s.sessionId)
  const closePicker = useZoteroPicker((s) => s.closePicker)

  const [status, setStatus] = useState<ZoteroStatus | null>(null)
  const [collections, setCollections] = useState<ZoteroCollection[]>([])
  const [items, setItems] = useState<ZoteroItem[]>([])
  const [activeCollection, setActiveCollection] = useState<number | null>(null)
  const [query, setQuery] = useState('')
  const [selectedIds, setSelectedIds] = useState<number[]>([])
  const [loading, setLoading] = useState(true)
  const [submitting, setSubmitting] = useState(false)

  const loadAll = useCallback(async (refresh = false) => {
    setLoading(true)
    try {
      const st = await backendApi.getZoteroStatus()
      setStatus(st)
      if (st.valid) {
        const [colsRes, itemsRes] = await Promise.all([
          backendApi.listZoteroCollections(refresh),
          backendApi.listZoteroItems({ refresh }),
        ])
        setCollections(colsRes.collections)
        setItems(itemsRes.items)
      } else {
        setCollections([])
        setItems([])
      }
    } catch (err) {
      showToast({ text: err instanceof Error ? err.message : '读取 Zotero 文库失败', type: 'error' })
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void loadAll(false)
  }, [loadAll])

  // 搜索词或合集变化时防抖拉取
  useEffect(() => {
    if (!status?.valid) return
    const timer = window.setTimeout(() => {
      void backendApi
        .listZoteroItems({ q: query.trim(), collectionId: activeCollection })
        .then((res) => setItems(res.items))
        .catch(() => {})
    }, 160)
    return () => window.clearTimeout(timer)
  }, [query, activeCollection, status?.valid])

  const toggleSelect = (id: number, exists: boolean) => {
    if (!exists) {
      showToast({ text: '该条目的本地 PDF 文件不存在，无法引用', type: 'error' })
      return
    }
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]))
  }

  const handleConfirm = async (idsToLink = selectedIds) => {
    if (idsToLink.length === 0 || submitting) return
    setSubmitting(true)
    try {
      const res = await linkZoteroDraftItems(sessionId, idsToLink)
      if (res.errors.length > 0) {
        showToast({ text: res.errors[0], type: 'error' })
      }
      if (res.files.length > 0) {
        showToast({
          text: `已从 Zotero 只读引用 ${res.files.length} 篇论文（零复制，并自动附带题录）`,
        })
        closePicker()
      }
    } catch (err) {
      showToast({ text: err instanceof Error ? err.message : '引用 Zotero 论文失败', type: 'error' })
    } finally {
      setSubmitting(false)
    }
  }

  const handlePickOtherLocal = async () => {
    closePicker()
    try {
      const res = await linkLocalDraftFiles(sessionId)
      if (res.errors && res.errors.length > 0) {
        showToast({ text: res.errors[0], type: 'error' })
      } else if (!res.cancelled && res.files.length > 0) {
        showToast({ text: `已只读引用 ${res.files.length} 个本地文件` })
      }
    } catch (err) {
      showToast({ text: err instanceof Error ? err.message : '选择本地文件失败', type: 'error' })
    }
  }

  const handlePickZoteroDir = async () => {
    try {
      const picked = await backendApi.pickDataDir()
      if (picked.cancelled || !picked.path) return
      await patchAppSettings({ zoteroDataDir: picked.path })
      await loadAll(true)
    } catch (err) {
      showToast({ text: err instanceof Error ? err.message : '选择目录失败', type: 'error' })
    }
  }

  return (
    <Modal
      title="从 Zotero 文库引用论文"
      closable
      onClose={() => {
        if (!submitting) closePicker()
      }}
      className="stepchat-zotero-modal"
      mainClassName="stepchat-zotero-main"
      footer={
        <div className="stepchat-zotero-footer">
          <button
            type="button"
            className="stepchat-mini-link"
            disabled={submitting}
            onClick={() => void handlePickOtherLocal()}
          >
            选择本机其他文件...
          </button>
          <div style={{ display: 'flex', gap: 8 }}>
            <Button variant="outlined" size="m" disabled={submitting} onClick={closePicker}>
              取消
            </Button>
            <Button
              size="m"
              disabled={submitting || selectedIds.length === 0}
              onClick={() => void handleConfirm()}
            >
              {submitting
                ? '正在解析引用...'
                : selectedIds.length > 0
                  ? `引用选中论文 (${selectedIds.length})`
                  : '引用选中论文'}
            </Button>
          </div>
        </div>
      }
    >
      {!loading && status && !status.valid ? (
        <div className="stepchat-zotero-empty-setup">
          <div style={{ fontWeight: 500, fontSize: 14 }}>未检测到有效的 Zotero 7 文库</div>
          <div style={{ fontSize: 13, color: 'var(--dsr-text-secondary)' }}>
            {status.error || '请选择包含 zotero.sqlite 的 Zotero 数据目录（如 D:\\Zotero\\project）。'}
          </div>
          <Button size="m" onClick={() => void handlePickZoteroDir()}>
            选择 Zotero 数据目录
          </Button>
        </div>
      ) : (
        <>
          <div className="stepchat-zotero-searchbar">
            <div className="stepchat-sider-search" style={{ flex: 1 }}>
              <IconSearchOutline16 />
              <input
                type="search"
                autoFocus
                value={query}
                placeholder="搜索论文标题、作者、标签（如 超构表面）、年份或期刊（双击直接添加）..."
                onChange={(e) => setQuery(e.target.value)}
              />
            </div>
            <button
              type="button"
              className="stepchat-mini-btn"
              disabled={loading}
              title="立即刷新同步 Zotero 最新导入的论文"
              onClick={() => void loadAll(true)}
              style={{ display: 'inline-flex', alignItems: 'center', gap: 4, height: 34 }}
            >
              <IconRefreshOutline16 />
              <span>刷新</span>
            </button>
          </div>

          <div className="stepchat-zotero-body">
            <div className="stepchat-zotero-cols">
              <button
                type="button"
                className={clsx('stepchat-zotero-col-item', activeCollection === null && 'active')}
                onClick={() => setActiveCollection(null)}
              >
                <span className="stepchat-zotero-col-name">全部论文</span>
                <span className="stepchat-zotero-col-cnt">{status?.pdfCount ?? 0}</span>
              </button>
              {collections.map((col) => (
                <button
                  key={col.id}
                  type="button"
                  className={clsx('stepchat-zotero-col-item', activeCollection === col.id && 'active')}
                  style={{ paddingLeft: 10 + col.depth * 14 }}
                  onClick={() => setActiveCollection(col.id)}
                  title={col.name}
                >
                  <span className="stepchat-zotero-col-name">{col.name}</span>
                  {col.pdfCount > 0 ? (
                    <span className="stepchat-zotero-col-cnt">{col.pdfCount}</span>
                  ) : null}
                </button>
              ))}
            </div>

            <div className="stepchat-zotero-list">
              {loading ? (
                <div className="stepchat-empty-list">正在读取 Zotero 7 文库快照...</div>
              ) : items.length === 0 ? (
                <div className="stepchat-empty-list">未找到匹配的 PDF 论文</div>
              ) : (
                items.map((item) => {
                  const checked = selectedIds.includes(item.attachmentItemId)
                  return (
                    <div
                      key={item.attachmentItemId}
                      className={clsx(
                        'stepchat-zotero-item',
                        checked && 'selected',
                        !item.exists && 'missing'
                      )}
                      onClick={() => toggleSelect(item.attachmentItemId, item.exists)}
                      onDoubleClick={() => {
                        if (item.exists) {
                          void handleConfirm([item.attachmentItemId])
                        }
                      }}
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        disabled={!item.exists}
                        readOnly
                        className="stepchat-zotero-checkbox"
                      />
                      <div className="stepchat-zotero-item-body">
                        <div className="stepchat-zotero-item-title">{item.title}</div>
                        <div className="stepchat-zotero-item-meta">
                          {[
                            item.authors,
                            item.year,
                            item.publication,
                            item.exists ? formatSize(item.sizeBytes) : '本地 PDF 缺失',
                          ]
                            .filter(Boolean)
                            .join(' · ')}
                        </div>
                        {item.tags && item.tags.length > 0 ? (
                          <div className="stepchat-zotero-tags">
                            {item.tags.slice(0, 4).map((tag) => (
                              <span key={tag} className="stepchat-zotero-tag">
                                {tag}
                              </span>
                            ))}
                          </div>
                        ) : null}
                      </div>
                    </div>
                  )
                })
              )}
            </div>
          </div>
        </>
      )}
    </Modal>
  )
}
