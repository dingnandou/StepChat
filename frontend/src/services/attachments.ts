export const ACCEPTED_EXTS = [
  'pdf',
  'txt',
  'md',
  'markdown',
  'docx',
  'csv',
  'png',
  'jpg',
  'jpeg',
  'webp',
  'py',
  'm',
  'c',
  'cc',
  'cpp',
  'h',
  'hpp',
  'js',
  'ts',
  'tsx',
  'jsx',
  'html',
  'css',
  'sh',
  'bash',
  'ps1',
  'tex',
  'bib',
  'v',
  'sv',
  'json',
  'yaml',
  'yml',
  'toml',
  'xml',
  'sql',
  'r',
] as const

export const ACCEPT = ACCEPTED_EXTS.map((ext) => `.${ext}`).join(',')
export const MAX_COUNT = 50
export const MAX_SIZE_MB = 100

export const getFileExt = (name: string) => {
  const dot = name.lastIndexOf('.')
  return dot > 0 ? name.slice(dot + 1).toLowerCase() : ''
}

export const getExtension = (name: string) => getFileExt(name).toUpperCase()

export const isImage = (mimeOrName: string) =>
  mimeOrName.startsWith('image/') || ['png', 'jpg', 'jpeg', 'webp'].includes(getFileExt(mimeOrName))

export const getFileContentUrl = (attachmentId: string) =>
  `/api/files/${encodeURIComponent(attachmentId)}/content`

export const getPdfPageImageUrl = (attachmentId: string, pageNum: number, dpi = 144) =>
  `/api/files/${encodeURIComponent(attachmentId)}/page/${pageNum}/image?dpi=${dpi}`

export const formatSize = (bytes: number) => {
  if (bytes < 1024) {
    return `${bytes} B`
  }
  const units = ['KB', 'MB', 'GB']
  let value = bytes / 1024
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024
    unit++
  }
  return `${value < 10 ? value.toFixed(1) : Math.round(value)} ${units[unit]}`
}
