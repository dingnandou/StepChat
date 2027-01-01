export type Category = {
  id: string
  name: string
  sortOrder: number
  sessionCount: number
  createdAt: number
}

export type ModelItem = {
  id: string
  providerId: string
  modelId: string
  displayName: string
  contextWindow: number
  maxOutputTokens: number
  supportsVision: boolean
  supportsReasoning: boolean
  reasoningEfforts: string[]
  supportsStream: boolean
  isDefault: boolean
}

export type ProviderItem = {
  id: string
  name: string
  protocol: string
  baseUrl: string
  isStepPlan: boolean
  enabled: boolean
  hasApiKey: boolean
  maskedApiKey: string
  secretStorage: string
  models: ModelItem[]
}

export type MarkdownRun = {
  text: string
  bold?: boolean
  italic?: boolean
  sup?: boolean
  sub?: boolean
  link?: string
}

export type MarkdownBlock = {
  type: 'heading' | 'paragraph' | 'caption' | 'list_item'
  level?: number
  runs: MarkdownRun[]
}

export type MarkdownPage = {
  pageNum: number
  blocks: MarkdownBlock[]
}

export type BackendAttachment = {
  id: string
  sha256: string
  mode: 'imported' | 'linked'
  name: string
  size: number
  mimeType: string
  isImage: boolean
  pageCount: number
  parseStatus: 'pending' | 'parsing' | 'ready' | 'error'
  parseError?: string | null
  externalPath?: string | null
  missing?: boolean
  deduplicated?: boolean
  selectedPages?: number[]
  zoteroMeta?: {
    source?: string
    attachmentKey?: string
    title?: string
    authors?: string
    year?: string
    publication?: string
    doi?: string
  } | null
  createdAt: number
}

export type ThinkingBlock = {
  type: 'thinking'
  thinking: string
  startedAt?: number
  endedAt?: number
  elapsedSeconds?: number
}

export type TextBlock = {
  type: 'text'
  text: string
}

export type WebSearchSource = {
  title: string
  url: string
  siteName?: string
  snippet?: string
  publishedAt?: string | null
  position?: number
}

export type SearchBlock = {
  type: 'search'
  id: string
  tool: 'web_search' | 'fetch_webpage' | string
  query: string
  url?: string | null
  status: 'searching' | 'done' | 'error'
  results: WebSearchSource[]
  error?: string | null
  startedAt?: number
  endedAt?: number
}

export type ReplyBlock = ThinkingBlock | TextBlock | SearchBlock

export type MessageUsage = {
  promptTokens: number
  completionTokens: number
  cachedTokens: number
  estimated: boolean
}

export type MessageError = {
  kind: string
  message: string
  status?: number | null
  retryable?: boolean
}

export type ChatMessage = {
  id: string
  parentId?: string | null
  selectedChildId?: string | null
  role: 'user' | 'assistant'
  content: string
  files: BackendAttachment[]
  blocks: ReplyBlock[]
  providerId?: string | null
  modelId?: string | null
  thinking?: boolean
  reasoningEffort?: string | null
  status: 'pending' | 'streaming' | 'done' | 'stopped' | 'error'
  stopReason?: string | null
  error?: MessageError | null
  usage?: MessageUsage | null
  createdAt: number
}

export type SessionSummary = {
  id: string
  title: string
  categoryId?: string | null
  pinned: boolean
  archived: boolean
  providerId?: string | null
  modelId?: string | null
  createdAt: number
  updatedAt: number
}

export type SessionDetail = SessionSummary & {
  rootMessageId?: string | null
  contextSummary?: string | null
  messages: ChatMessage[]
  usageSummary?: {
    promptTokens: number
    completionTokens: number
    cachedTokens: number
    totalTokens: number
  }
}

export type AppSettings = {
  locale: 'zh-CN' | 'en-US'
  themePreference: 'light' | 'dark' | 'system'
  fontSize: 'small' | 'medium' | 'large'
  contentWidth: 'narrow' | 'standard' | 'wide'
  thinkingDefaultOpen: boolean
  codeWrap: boolean
  thinking: boolean
  reasoningEffort: string
  webSearch: boolean
  siderCollapsed: boolean
  cacheLimitMb: number
  requestTimeoutSec: number
  autoTitleMode: 'local' | 'ai'
  maxAutoBackups: number
  contextBudgetRatio: number
  activeProviderId: string
  activeModelId: string
  zoteroDataDir: string
  zoteroAttachmentBaseDir: string
}

export type ZoteroStatus = {
  configured: boolean
  valid: boolean
  dataDir: string
  attachmentBaseDir: string
  pdfCount: number
  collectionCount: number
  error: string | null
}

export type ZoteroCollection = {
  id: number
  key: string
  name: string
  parentId: number | null
  depth: number
  pdfCount: number
}

export type ZoteroItem = {
  attachmentItemId: number
  parentItemId: number | null
  attachmentKey: string
  title: string
  authors: string
  tags?: string[]
  year: string
  publication: string
  doi: string
  filename: string
  exists: boolean
  sizeBytes: number
  dateAdded: string
}

export type ContextInfo = {
  estimatedTokens: number
  contextWindow: number
  usageRatio: number
  warning: boolean
  hasSummary: boolean
  visibleMessageCount: number
  estimated: boolean
}

export type UsageBucket = {
  requests: number
  promptTokens: number
  completionTokens: number
  cachedTokens: number
  totalTokens: number
  exactTokens: number
  estimatedTokens: number
}

export type UsageStats = {
  today: UsageBucket
  month: UsageBucket
  allTime: UsageBucket
  byModelThisMonth: Array<{
    providerId: string
    modelId: string
    requests: number
    promptTokens: number
    completionTokens: number
    cachedTokens: number
    totalTokens: number
    hasEstimated: boolean
  }>
  stepPlanQuota: {
    officialApiAvailable: boolean
    consoleUrl: string
    note: string
  }
}

export type StorageStats = {
  dataDir: string
  dbBytes: number
  papersBytes: number
  imagesBytes: number
  othersBytes: number
  parsedBytes: number
  cacheBytes: number
  logsBytes: number
  backupsBytes: number
  totalBytes: number
  diskFreeBytes: number
  diskTotalBytes: number
  cacheLimitMb: number
  sessionCount: number
  attachmentCount: number
  linkedAttachmentCount: number
}

export type BackupItem = {
  filename: string
  sizeBytes: number
  createdAt: number
}

export class BackendError extends Error {
  constructor(
    message: string,
    readonly status?: number,
    readonly detail?: unknown
  ) {
    super(message)
    this.name = 'BackendError'
  }
}

async function parseError(res: Response): Promise<BackendError> {
  const text = await res.text().catch(() => '')
  try {
    const body = JSON.parse(text) as { detail?: unknown }
    if (typeof body.detail === 'string') {
      return new BackendError(body.detail, res.status, body.detail)
    }
    if (body.detail && typeof body.detail === 'object' && 'message' in body.detail) {
      return new BackendError(String((body.detail as { message: unknown }).message), res.status, body.detail)
    }
  } catch {
    // ignore
  }
  return new BackendError(text || res.statusText || `HTTP ${res.status}`, res.status)
}

export async function apiJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    ...init,
    headers: {
      ...(init?.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }),
      ...(init?.headers ?? {}),
    },
  })
  if (!res.ok) {
    throw await parseError(res)
  }
  return (await res.json()) as T
}

export type SseFrame = {
  event: string
  data: Record<string, unknown>
}

export async function* streamSse(
  url: string,
  body: unknown,
  signal: AbortSignal
): AsyncGenerator<SseFrame> {
  const res = await fetch(url, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
    },
    body: JSON.stringify(body),
    signal,
  })
  if (!res.ok) {
    throw await parseError(res)
  }
  if (!res.body) {
    throw new BackendError('后端未返回流式响应体')
  }
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  try {
    while (true) {
      const { value, done } = await reader.read()
      if (done) {
        break
      }
      buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n')
      let boundary = buffer.indexOf('\n\n')
      while (boundary !== -1) {
        const block = buffer.slice(0, boundary)
        buffer = buffer.slice(boundary + 2)
        let eventName = 'message'
        const dataLines: string[] = []
        for (const line of block.split('\n')) {
          if (line.startsWith('event:')) {
            eventName = line.slice(6).trim()
          } else if (line.startsWith('data:')) {
            dataLines.push(line.slice(5).trim())
          }
        }
        if (dataLines.length > 0) {
          try {
            yield {
              event: eventName,
              data: JSON.parse(dataLines.join('\n')) as Record<string, unknown>,
            }
          } catch {
            // ignore invalid frame
          }
        }
        boundary = buffer.indexOf('\n\n')
      }
    }
  } finally {
    reader.releaseLock()
  }
}

export const backendApi = {
  health: () => apiJson<{ ok: boolean; dataDir: string; pid: number }>('/api/health'),
  getSettings: () =>
    apiJson<{
      settings: AppSettings
      dataDir: string
      stepPlanConsoleUrl: string
      privacyNotice: string
    }>('/api/settings'),
  patchSettings: (updates: Partial<AppSettings>) =>
    apiJson<{ settings: AppSettings }>('/api/settings', {
      method: 'PATCH',
      body: JSON.stringify({ updates }),
    }),

  listProviders: () =>
    apiJson<{ providers: ProviderItem[]; secretStorage: string }>('/api/providers'),
  createProvider: (payload: {
    name: string
    protocol?: string
    baseUrl: string
    apiKey?: string
    isStepPlan?: boolean
    enabled?: boolean
  }) => apiJson<ProviderItem>('/api/providers', { method: 'POST', body: JSON.stringify(payload) }),
  updateProvider: (
    id: string,
    payload: {
      name?: string
      protocol?: string
      baseUrl?: string
      apiKey?: string
      clearApiKey?: boolean
      enabled?: boolean
    }
  ) => apiJson<ProviderItem>(`/api/providers/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify(payload) }),
  deleteProvider: (id: string) =>
    apiJson<{ ok: boolean }>(`/api/providers/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  createModel: (
    providerId: string,
    payload: {
      modelId: string
      displayName: string
      contextWindow: number
      maxOutputTokens: number
      supportsVision: boolean
      supportsReasoning: boolean
      reasoningEfforts: string[]
      supportsStream: boolean
    }
  ) =>
    apiJson<ModelItem>(`/api/providers/${encodeURIComponent(providerId)}/models`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  deleteModel: (modelRowId: string) =>
    apiJson<{ ok: boolean }>(`/api/providers/models/${encodeURIComponent(modelRowId)}`, {
      method: 'DELETE',
    }),
  testProvider: (
    providerId: string,
    payload?: { baseUrl?: string; apiKey?: string; modelId?: string }
  ) =>
    apiJson<{ ok: boolean; method: string; message: string; models?: string[] }>(
      `/api/providers/${encodeURIComponent(providerId)}/test`,
      { method: 'POST', body: JSON.stringify(payload ?? {}) }
    ),

  listCategories: () => apiJson<Category[]>('/api/categories'),
  createCategory: (name: string) =>
    apiJson<Category>('/api/categories', { method: 'POST', body: JSON.stringify({ name }) }),
  updateCategory: (id: string, name: string) =>
    apiJson<Category>(`/api/categories/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      body: JSON.stringify({ name }),
    }),
  deleteCategory: (id: string) =>
    apiJson<{ ok: boolean }>(`/api/categories/${encodeURIComponent(id)}`, { method: 'DELETE' }),

  listSessions: (params: { q?: string; categoryId?: string | null; archived?: boolean } = {}) => {
    const qs = new URLSearchParams()
    if (params.q) qs.set('q', params.q)
    if (params.categoryId) qs.set('categoryId', params.categoryId)
    if (params.archived) qs.set('archived', 'true')
    const suffix = qs.toString() ? `?${qs.toString()}` : ''
    return apiJson<SessionSummary[]>(`/api/sessions${suffix}`)
  },
  getSession: (id: string) => apiJson<SessionDetail>(`/api/sessions/${encodeURIComponent(id)}`),
  updateSession: (
    id: string,
    payload: {
      title?: string
      categoryId?: string | null
      clearCategory?: boolean
      pinned?: boolean
      archived?: boolean
      providerId?: string
      modelId?: string
      contextSummary?: string
    }
  ) =>
    apiJson<SessionSummary>(`/api/sessions/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  deleteSession: (id: string) =>
    apiJson<{ ok: boolean }>(`/api/sessions/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  selectVersion: (sessionId: string, messageId: string) =>
    apiJson<SessionDetail>(`/api/sessions/${encodeURIComponent(sessionId)}/select-version`, {
      method: 'POST',
      body: JSON.stringify({ messageId }),
    }),
  getContextInfo: (sessionId: string) =>
    apiJson<ContextInfo>(`/api/sessions/${encodeURIComponent(sessionId)}/context-info`),

  stopChat: (sessionId: string) =>
    apiJson<{ ok: boolean }>(`/api/chat/stop/${encodeURIComponent(sessionId)}`, { method: 'POST' }),
  summarizeSession: (sessionId: string) =>
    apiJson<{ ok: boolean; summary: string }>(`/api/chat/summarize/${encodeURIComponent(sessionId)}`, {
      method: 'POST',
    }),
  aiAutoTitle: (sessionId: string) =>
    apiJson<{ ok: boolean; title: string }>(`/api/chat/auto-title/${encodeURIComponent(sessionId)}`, {
      method: 'POST',
    }),
  streamQuickTranslate: (
    payload: {
      text: string
      context?: string
      docName?: string
      pageNum?: number
      providerId?: string | null
      modelId?: string | null
    },
    signal: AbortSignal
  ) => streamSse('/api/chat/quick-translate', payload, signal),

  uploadFiles: (files: File[]) => {
    const form = new FormData()
    for (const file of files) {
      form.append('files', file)
    }
    return apiJson<{ files: BackendAttachment[] }>('/api/files/upload', {
      method: 'POST',
      body: form,
    })
  },
  pickLocalFiles: () =>
    apiJson<{ files: BackendAttachment[]; errors?: string[]; cancelled?: boolean }>(
      '/api/files/pick-local',
      { method: 'POST' }
    ),
  relinkFilePick: (attachmentId: string) =>
    apiJson<{ cancelled: boolean; file?: BackendAttachment }>(
      `/api/files/${encodeURIComponent(attachmentId)}/relink-pick`,
      { method: 'POST' }
    ),
  getAttachmentPages: (attachmentId: string) =>
    apiJson<{
      attachment: BackendAttachment
      pages: Array<{ pageNum: number; sectionTitle: string; text: string }>
    }>(`/api/files/${encodeURIComponent(attachmentId)}/pages`),
  getAttachmentMarkdown: (attachmentId: string) =>
    apiJson<{
      attachment: BackendAttachment
      pages: MarkdownPage[]
      structured: boolean
    }>(`/api/files/${encodeURIComponent(attachmentId)}/markdown`),
  listPdfPageImages: (attachmentId: string, pageNum: number) =>
    apiJson<{
      images: Array<{ index: number; filename: string; width: number; height: number; size_bytes: number }>
    }>(`/api/files/${encodeURIComponent(attachmentId)}/page/${pageNum}/images`),

  getUsage: () => apiJson<UsageStats>('/api/usage'),
  getStorageStats: () => apiJson<StorageStats>('/api/storage/stats'),
  clearCache: () => apiJson<{ ok: boolean; removedFiles: number; freedBytes: number }>('/api/storage/clear-cache', { method: 'POST' }),
  cleanOrphans: () => apiJson<{ ok: boolean; removed_count: number; freed_bytes: number }>('/api/storage/clean-orphans', { method: 'POST' }),
  clearLogs: () => apiJson<{ ok: boolean; removedFiles: number; freedBytes: number }>('/api/storage/clear-logs', { method: 'POST' }),
  vacuumDb: () => apiJson<{ ok: boolean; freedBytes: number }>('/api/storage/vacuum', { method: 'POST' }),
  pickDataDir: () => apiJson<{ cancelled: boolean; path: string }>('/api/storage/pick-data-dir', { method: 'POST' }),
  migrateDataDir: (targetDir: string) =>
    apiJson<{ ok: boolean; newDataDir: string; message: string }>('/api/storage/migrate-data-dir', {
      method: 'POST',
      body: JSON.stringify({ targetDir }),
    }),

  listBackups: () => apiJson<{ backups: BackupItem[] }>('/api/backup/list'),
  createBackup: () => apiJson<BackupItem & { ok: boolean }>('/api/backup/create', { method: 'POST' }),
  restoreBackup: (file: File) => {
    const form = new FormData()
    form.append('file', file)
    return apiJson<{ ok: boolean; safetyBackup: string; message: string }>('/api/backup/restore', {
      method: 'POST',
      body: form,
    })
  },

  getZoteroStatus: () => apiJson<ZoteroStatus>('/api/zotero/status'),
  autoDetectZotero: () =>
    apiJson<{ found: boolean; dataDir: string; attachmentBaseDir: string; status?: ZoteroStatus; message?: string }>(
      '/api/zotero/auto-detect',
      { method: 'POST' }
    ),
  listZoteroCollections: (refresh = false) =>
    apiJson<{ collections: ZoteroCollection[] }>(
      `/api/zotero/collections${refresh ? '?refresh=true' : ''}`
    ),
  listZoteroItems: (params: { q?: string; collectionId?: number | null; refresh?: boolean } = {}) => {
    const qs = new URLSearchParams()
    if (params.q) qs.set('q', params.q)
    if (params.collectionId !== undefined && params.collectionId !== null) {
      qs.set('collectionId', String(params.collectionId))
    }
    if (params.refresh) qs.set('refresh', 'true')
    const suffix = qs.toString() ? `?${qs.toString()}` : ''
    return apiJson<{ items: ZoteroItem[] }>(`/api/zotero/items${suffix}`)
  },
  linkZoteroItems: (attachmentItemIds: number[]) =>
    apiJson<{ files: BackendAttachment[]; errors: string[] }>('/api/zotero/link', {
      method: 'POST',
      body: JSON.stringify({ attachmentItemIds }),
    }),
}
