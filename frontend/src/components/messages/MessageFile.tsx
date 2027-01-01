import clsx from 'clsx'
import { getFileContentUrl } from '../../services/attachments.js'
import type { FileAttachment } from '../../services/chat/types.js'
import { FileCard } from '../files/FileCard.js'
import { useFilePreview } from '../files/FilePreviewModal.js'
import styles from './MessageFile.module.css'

export const MessageFile = ({ file }: { file: FileAttachment }) => {
  const openPreview = useFilePreview((s) => s.open)

  if (file.isImage && !file.missing) {
    return (
      <div
        className={clsx(styles.image, styles.imageThumb)}
        title={`${file.name}（点击放大预览）`}
        style={{ cursor: 'pointer' }}
        onClick={() => openPreview(file)}
      >
        <img src={getFileContentUrl(file.id)} alt={file.name} />
      </div>
    )
  }

  const tags: string[] = []
  if (file.mode === 'linked') tags.push('本地引用')
  if (file.missing) tags.push('路径失效')
  if (file.pageCount > 0) tags.push(`${file.pageCount}页`)
  if (file.selectedPages && file.selectedPages.length > 0) {
    tags.push(`视觉页p.${file.selectedPages.join(',')}`)
  }
  const caption = tags.length > 0 ? `${file.name} [${tags.join(' · ')}]` : file.name

  return (
    <div
      onClick={() => openPreview(file, file.selectedPages?.[0] ?? 1)}
      style={{ cursor: 'pointer' }}
      title="点击预览论文页面、提取文本或发送指定页给视觉模型"
    >
      <FileCard
        name={caption}
        size={file.size}
        status={file.missing || file.parseStatus === 'error' ? 'error' : 'done'}
        error={
          file.missing
            ? '本地原文件已移动，点击重新关联'
            : file.parseError ?? undefined
        }
      />
    </div>
  )
}
