import { memo } from 'react'
import { getFileContentUrl } from '../../services/attachments.js'
import type { DraftAttachment } from '../../services/chat/drafts.js'
import { IconCloseFill14 } from '../base/icons.js'
import { FileCard } from '../files/FileCard.js'
import { useFilePreview } from '../files/FilePreviewModal.js'
import styles from './ChatInput.module.css'

export const DraftAttachments = memo(function DraftAttachments({
  items,
  onRemove,
}: {
  items: DraftAttachment[]
  onRemove: (id: string) => void
}) {
  const openPreview = useFilePreview((s) => s.open)
  if (items.length === 0) {
    return null
  }
  return (
    <div className={styles.attachments}>
      {items.map((item) => {
        const status =
          item.status === 'uploading' ? 'uploading' : item.status === 'error' ? 'error' : 'done'
        if (item.isImage && item.attachment && status === 'done') {
          return (
            <div
              key={item.localId}
              className={styles.attachment}
              title={item.name}
              onClick={() => openPreview(item.attachment!)}
              style={{ cursor: 'pointer' }}
            >
              <img src={getFileContentUrl(item.attachment.id)} alt={item.name} />
              <button
                type="button"
                className={styles.remove}
                aria-label="删除"
                onClick={(e) => {
                  e.stopPropagation()
                  onRemove(item.localId)
                }}
              >
                <IconCloseFill14 />
              </button>
            </div>
          )
        }
        const badgeParts: string[] = []
        if (item.attachment?.mode === 'linked') badgeParts.push('本地引用')
        if (item.attachment?.pageCount) badgeParts.push(`${item.attachment.pageCount}页`)
        if (item.selectedPages.length > 0) badgeParts.push(`已选p.${item.selectedPages.join(',')}`)
        const displayName =
          badgeParts.length > 0 ? `${item.name} [${badgeParts.join(' · ')}]` : item.name
        return (
          <div
            key={item.localId}
            onClick={() => {
              if (item.attachment && status === 'done') {
                openPreview(item.attachment, item.selectedPages[0] ?? 1)
              }
            }}
            style={{ cursor: item.attachment && status === 'done' ? 'pointer' : 'default' }}
          >
            <FileCard
              name={displayName}
              size={item.size}
              status={status}
              error={item.error}
              onRemove={() => onRemove(item.localId)}
            />
          </div>
        )
      })}
    </div>
  )
})
