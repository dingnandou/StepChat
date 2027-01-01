import { create } from 'zustand'
import {
  backendApi,
  streamSse,
  type Category,
  type ContextInfo,
  type MessageError,
  type MessageUsage,
  type SearchBlock,
  type SessionDetail,
} from '../backend.js'
import { initSettings, useSettings } from '../settings.js'
import { clearDraft, getDraft, isDraftReady } from './drafts.js'
import {
  toSessionSummary,
  type AssistantMessage,
  type Message,
  type Session,
  type SessionSummary,
  type UserMessage,
} from './types.js'

type ChatState = {
  ready: boolean
  initError: boolean
  categories: Category[]
  sessions: SessionSummary[]
  sessionCache: Record<string, Session>
  sessionLoadErrors: Record<string, boolean>
  activeId: string | null
  streaming: Record<string, AbortController>
  searchQuery: string
  activeCategoryId: string | null
  showArchived: boolean
  contextInfo: Record<string, ContextInfo>
  maxHistoryRounds: number | null
}

export const useChatStore = create<ChatState>(() => ({
  ready: false,
  initError: false,
  categories: [],
  sessions: [],
  sessionCache: {},
  sessionLoadErrors: {},
  activeId: null,
  streaming: {},
  searchQuery: '',
  activeCategoryId: null,
  showArchived: false,
  contextInfo: {},
  maxHistoryRounds: null,
}))

const { getState: get, setState: set } = useChatStore

// 前端内存 LRU 上限：最多常驻最近访问的 8 个完整会话（不含活跃/流式中的会话），其余按需 5ms 内从本地 SQLite 重载
const MAX_CACHED_SESSIONS = 8
const sessionLruOrder: string[] = []

const putSessionWithLru = (
  state: ChatState,
  id: string,
  session: Session
): Pick<ChatState, 'sessionCache' | 'contextInfo'> => {
  const existingIdx = sessionLruOrder.indexOf(id)
  if (existingIdx !== -1) sessionLruOrder.splice(existingIdx, 1)
  sessionLruOrder.push(id)

  const nextCache: Record<string, Session> = { ...state.sessionCache, [id]: session }
  let nextCtx = state.contextInfo

  if (Object.keys(nextCache).length > MAX_CACHED_SESSIONS) {
    for (let i = 0; i < sessionLruOrder.length && Object.keys(nextCache).length > MAX_CACHED_SESSIONS; ) {
      const candidate = sessionLruOrder[i]
      if (candidate === id || candidate === state.activeId || Object.hasOwn(state.streaming, candidate)) {
        i += 1
        continue
      }
      sessionLruOrder.splice(i, 1)
      delete nextCache[candidate]
      if (Object.hasOwn(nextCtx, candidate)) {
        if (nextCtx === state.contextInfo) nextCtx = { ...state.contextInfo }
        delete nextCtx[candidate]
      }
    }
  }
  return { sessionCache: nextCache, contextInfo: nextCtx }
}

const toSessionModel = (detail: SessionDetail): Session => ({
  id: detail.id,
  title: detail.title,
  categoryId: detail.categoryId ?? null,
  pinned: detail.pinned,
  archived: detail.archived,
  providerId: detail.providerId ?? null,
  modelId: detail.modelId ?? null,
  contextSummary: detail.contextSummary ?? null,
  createdAt: detail.createdAt,
  updatedAt: detail.updatedAt,
  rootMessageId: detail.rootMessageId ?? null,
  usageSummary: detail.usageSummary,
  messages: detail.messages.map((m): Message =>
    m.role === 'user'
      ? ({
          id: m.id,
          parentId: m.parentId ?? null,
          selectedChildId: m.selectedChildId ?? undefined,
          role: 'user',
          content: m.content,
          files: m.files ?? [],
          createdAt: m.createdAt,
        } satisfies UserMessage)
      : ({
          id: m.id,
          parentId: m.parentId ?? null,
          selectedChildId: m.selectedChildId ?? undefined,
          role: 'assistant',
          providerId: m.providerId ?? null,
          modelId: m.modelId ?? null,
          thinking: Boolean(m.thinking),
          reasoningEffort: m.reasoningEffort ?? null,
          status: m.status,
          blocks: m.blocks ?? [],
          stopReason: m.stopReason ?? null,
          usage: m.usage ?? null,
          error: m.error ?? null,
          createdAt: m.createdAt,
        } satisfies AssistantMessage)
  ),
})

export const refreshCategories = async () => {
  const categories = await backendApi.listCategories()
  set({ categories })
  return categories
}

export const refreshSessions = async () => {
  const { searchQuery, activeCategoryId, showArchived } = get()
  const sessions = await backendApi.listSessions({
    q: searchQuery.trim() || undefined,
    categoryId: activeCategoryId,
    archived: showArchived,
  })
  set({ sessions })
  return sessions
}

export const initChat = async (): Promise<void> => {
  set({ initError: false })
  try {
    await initSettings()
    const [categories, sessions] = await Promise.all([
      backendApi.listCategories(),
      backendApi.listSessions({ archived: false }),
    ])
    set({ ready: true, categories, sessions })
  } catch (err) {
    console.error('初始化 StepChat 失败:', err)
    set({ initError: true })
  }
}

export const setSearchQuery = (q: string) => {
  set({ searchQuery: q })
  void refreshSessions()
}

export const setActiveCategory = (categoryId: string | null) => {
  set({ activeCategoryId: categoryId, showArchived: false })
  void refreshSessions()
}

export const setShowArchived = (showArchived: boolean) => {
  set({ showArchived, activeCategoryId: showArchived ? null : get().activeCategoryId })
  void refreshSessions()
}

export const setMaxHistoryRounds = (rounds: number | null) => set({ maxHistoryRounds: rounds })

export const loadSessionDetail = async (id: string): Promise<Session | null> => {
  set((s) => ({ sessionLoadErrors: { ...s.sessionLoadErrors, [id]: false } }))
  try {
    const detail = await backendApi.getSession(id)
    const session = toSessionModel(detail)
    set((s) => putSessionWithLru(s, id, session))
    void refreshContextInfo(id)
    return session
  } catch (err) {
    console.error('加载会话详情失败:', err)
    set((s) => ({ sessionLoadErrors: { ...s.sessionLoadErrors, [id]: true } }))
    return null
  }
}

export const refreshContextInfo = async (sessionId: string) => {
  try {
    const info = await backendApi.getContextInfo(sessionId)
    set((s) => ({ contextInfo: { ...s.contextInfo, [sessionId]: info } }))
  } catch {
    // ignore
  }
}

export const newChat = () => {
  set({ activeId: null })
}

export const selectSession = (id: string) => {
  set({ activeId: id })
  void loadSessionDetail(id)
}

export const renameSession = async (id: string, title: string) => {
  const updated = await backendApi.updateSession(id, { title })
  set((s) => ({
    sessions: s.sessions.map((item) => (item.id === id ? updated : item)),
    sessionCache: s.sessionCache[id]
      ? { ...s.sessionCache, [id]: { ...s.sessionCache[id], title: updated.title } }
      : s.sessionCache,
  }))
}

export const togglePinSession = async (id: string, pinned: boolean) => {
  await backendApi.updateSession(id, { pinned })
  set((s) => ({
    sessionCache: s.sessionCache[id]
      ? { ...s.sessionCache, [id]: { ...s.sessionCache[id], pinned } }
      : s.sessionCache,
  }))
  await refreshSessions()
}

export const toggleArchiveSession = async (id: string, archived: boolean) => {
  await backendApi.updateSession(id, { archived })
  if (get().activeId === id && archived !== get().showArchived) {
    set({ activeId: null })
  }
  await Promise.all([refreshSessions(), refreshCategories()])
}

export const setSessionCategory = async (id: string, categoryId: string | null) => {
  await backendApi.updateSession(
    id,
    categoryId === null ? { clearCategory: true } : { categoryId }
  )
  set((s) => ({
    sessionCache: s.sessionCache[id]
      ? { ...s.sessionCache, [id]: { ...s.sessionCache[id], categoryId } }
      : s.sessionCache,
  }))
  await Promise.all([refreshSessions(), refreshCategories()])
}

export const setSessionModel = async (id: string, providerId: string, modelId: string) => {
  const updated = await backendApi.updateSession(id, { providerId, modelId })
  set((s) => ({
    sessions: s.sessions.map((item) => (item.id === id ? updated : item)),
    sessionCache: s.sessionCache[id]
      ? { ...s.sessionCache, [id]: { ...s.sessionCache[id], providerId, modelId } }
      : s.sessionCache,
  }))
  void refreshContextInfo(id)
}

export const removeSession = async (id: string): Promise<boolean> => {
  try {
    if (get().streaming[id]) {
      await stopReply(id)
    }
    await backendApi.deleteSession(id)
    clearDraft(id)
    const lruIdx = sessionLruOrder.indexOf(id)
    if (lruIdx !== -1) sessionLruOrder.splice(lruIdx, 1)
    set((s) => {
      const nextCache = { ...s.sessionCache }
      delete nextCache[id]
      return {
        sessions: s.sessions.filter((item) => item.id !== id),
        sessionCache: nextCache,
        activeId: s.activeId === id ? null : s.activeId,
      }
    })
    void refreshCategories()
    return true
  } catch (err) {
    console.error('删除对话失败:', err)
    return false
  }
}

export const createCategory = async (name: string) => {
  const cat = await backendApi.createCategory(name)
  await refreshCategories()
  return cat
}

export const renameCategory = async (id: string, name: string) => {
  await backendApi.updateCategory(id, name)
  await refreshCategories()
}

export const removeCategory = async (id: string) => {
  await backendApi.deleteCategory(id)
  if (get().activeCategoryId === id) {
    set({ activeCategoryId: null })
  }
  await Promise.all([refreshCategories(), refreshSessions()])
}

export const selectMessageVersion = async (sessionId: string, messageId: string) => {
  if (get().streaming[sessionId]) return
  const detail = await backendApi.selectVersion(sessionId, messageId)
  set((s) => ({
    sessionCache: { ...s.sessionCache, [sessionId]: toSessionModel(detail) },
  }))
  void refreshContextInfo(sessionId)
}

export const stopReply = async (sessionId: string) => {
  const controller = get().streaming[sessionId]
  controller?.abort()
  try {
    await backendApi.stopChat(sessionId)
  } catch {
    // ignore
  }
}

export const summarizeSession = async (sessionId: string) => {
  const res = await backendApi.summarizeSession(sessionId)
  set((s) => ({
    sessionCache: s.sessionCache[sessionId]
      ? {
          ...s.sessionCache,
          [sessionId]: { ...s.sessionCache[sessionId], contextSummary: res.summary },
        }
      : s.sessionCache,
  }))
  void refreshContextInfo(sessionId)
  return res.summary
}

const applyDeltaToMessage = (
  sessionId: string,
  assistantMsgId: string,
  updater: (msg: AssistantMessage) => AssistantMessage
) => {
  set((state) => {
    const sess = state.sessionCache[sessionId]
    if (!sess) return state
    return {
      sessionCache: {
        ...state.sessionCache,
        [sessionId]: {
          ...sess,
          messages: sess.messages.map((m) =>
            m.id === assistantMsgId && m.role === 'assistant' ? updater(m) : m
          ),
        },
      },
    }
  })
}

async function consumeChatStream(
  endpoint: string,
  payload: Record<string, unknown>,
  initialSessionId: string | null,
  onNewSession?: (sessionId: string) => void
) {
  const controller = new AbortController()
  let currentSessionId = initialSessionId
  let assistantId = ''

  // 32ms 微批量合并高频流式 delta，大幅降低长译文生成时的 React 重渲染与 CPU 占用
  let pendingThinking = ''
  let pendingThinkingTs = 0
  let pendingText = ''
  let pendingTextTs = 0
  let flushTimer: number | null = null

  const flushPendingDeltas = () => {
    if (flushTimer !== null) {
      window.clearTimeout(flushTimer)
      flushTimer = null
    }
    if (!currentSessionId || !assistantId || (!pendingThinking && !pendingText)) return
    const thinkChunk = pendingThinking
    const thinkTs = pendingThinkingTs || Date.now()
    const textChunk = pendingText
    const textTs = pendingTextTs || Date.now()
    pendingThinking = ''
    pendingThinkingTs = 0
    pendingText = ''
    pendingTextTs = 0

    applyDeltaToMessage(currentSessionId, assistantId, (msg) => {
      let blocks = [...msg.blocks]
      if (thinkChunk) {
        const last = blocks.at(-1)
        if (last && last.type === 'thinking' && last.endedAt === undefined) {
          blocks[blocks.length - 1] = { ...last, thinking: last.thinking + thinkChunk }
        } else {
          blocks.push({ type: 'thinking', thinking: thinkChunk, startedAt: thinkTs })
        }
      }
      if (textChunk) {
        blocks = blocks.map((b) =>
          b.type === 'thinking' && b.endedAt === undefined ? { ...b, endedAt: textTs } : b
        )
        const last = blocks.at(-1)
        if (last && last.type === 'text') {
          blocks[blocks.length - 1] = { ...last, text: last.text + textChunk }
        } else {
          blocks.push({ type: 'text', text: textChunk })
        }
      }
      return { ...msg, status: 'streaming', blocks }
    })
  }

  const scheduleFlush = () => {
    if (flushTimer === null) {
      flushTimer = window.setTimeout(flushPendingDeltas, 32)
    }
  }

  if (currentSessionId) {
    set((s) => ({ streaming: { ...s.streaming, [currentSessionId!]: controller } }))
  }

  try {
    for await (const frame of streamSse(endpoint, payload, controller.signal)) {
      if (frame.event === 'meta') {
        const sid = String(frame.data.sessionId)
        assistantId = String(frame.data.assistantMessageId)
        currentSessionId = sid
        set((s) => ({
          streaming: { ...s.streaming, [sid]: controller },
          activeId: sid,
        }))
        onNewSession?.(sid)
        // 从后端拉取包含新插入 user + pending assistant 的完整会话状态
        const detail = await backendApi.getSession(sid)
        const model = toSessionModel(detail)
        set((s) => {
          const summary = toSessionSummary(model)
          const exists = s.sessions.some((item) => item.id === sid)
          return {
            ...putSessionWithLru(s, sid, model),
            sessions: exists
              ? s.sessions.map((item) => (item.id === sid ? summary : item))
              : [summary, ...s.sessions],
          }
        })
      } else if (frame.event === 'thinking_delta' && currentSessionId && assistantId) {
        const text = String(frame.data.text ?? '')
        const ts = Number(frame.data.ts ?? Date.now())
        if (pendingText) flushPendingDeltas()
        if (!pendingThinkingTs) pendingThinkingTs = ts
        pendingThinking += text
        scheduleFlush()
      } else if (frame.event === 'text_delta' && currentSessionId && assistantId) {
        const text = String(frame.data.text ?? '')
        const ts = Number(frame.data.ts ?? Date.now())
        if (!pendingTextTs) pendingTextTs = ts
        pendingText += text
        scheduleFlush()
      } else if (frame.event === 'search_start' && currentSessionId && assistantId) {
        flushPendingDeltas()
        const block = frame.data.block as SearchBlock | undefined
        if (block && block.id) {
          const ts = Number(block.startedAt ?? Date.now())
          applyDeltaToMessage(currentSessionId, assistantId, (msg) => {
            const blocks = msg.blocks.map((b) =>
              b.type === 'thinking' && b.endedAt === undefined ? { ...b, endedAt: ts } : b
            )
            const idx = blocks.findIndex((b) => b.type === 'search' && b.id === block.id)
            if (idx >= 0) {
              blocks[idx] = block
            } else {
              blocks.push(block)
            }
            return { ...msg, status: 'streaming', blocks }
          })
        }
      } else if (frame.event === 'search_result' && currentSessionId && assistantId) {
        flushPendingDeltas()
        const block = frame.data.block as SearchBlock | undefined
        if (block && block.id) {
          applyDeltaToMessage(currentSessionId, assistantId, (msg) => {
            const blocks = [...msg.blocks]
            const idx = blocks.findIndex((b) => b.type === 'search' && b.id === block.id)
            if (idx >= 0) {
              blocks[idx] = block
            } else {
              blocks.push(block)
            }
            return { ...msg, status: 'streaming', blocks }
          })
        }
      } else if (frame.event === 'usage' && currentSessionId && assistantId) {
        const raw = frame.data.usage as Record<string, unknown> | undefined
        if (raw) {
          const usage: MessageUsage = {
            promptTokens: Number(raw.prompt_tokens ?? 0),
            completionTokens: Number(raw.completion_tokens ?? 0),
            cachedTokens: Number(raw.cached_tokens ?? 0),
            estimated: Boolean(raw.is_estimated),
          }
          applyDeltaToMessage(currentSessionId, assistantId, (msg) => ({ ...msg, usage }))
        }
      } else if (frame.event === 'error' && currentSessionId && assistantId) {
        flushPendingDeltas()
        const err = frame.data.error as MessageError
        applyDeltaToMessage(currentSessionId, assistantId, (msg) => ({
          ...msg,
          status: 'error',
          error: err,
        }))
      } else if (frame.event === 'done' && currentSessionId && assistantId) {
        flushPendingDeltas()
        const status = (frame.data.status as AssistantMessage['status']) ?? 'done'
        const stopReason = (frame.data.stopReason as string | null) ?? null
        const err = (frame.data.error as MessageError | null) ?? null
        const endTs = Date.now()
        applyDeltaToMessage(currentSessionId, assistantId, (msg) => ({
          ...msg,
          status,
          stopReason,
          error: err ?? msg.error,
          blocks: msg.blocks.map((b) =>
            b.type === 'thinking' && b.endedAt === undefined ? { ...b, endedAt: endTs } : b
          ),
        }))
      }
    }
  } catch (err) {
    flushPendingDeltas()
    if (!controller.signal.aborted && currentSessionId && assistantId) {
      const msg = err instanceof Error ? err.message : '流式连接意外中断'
      applyDeltaToMessage(currentSessionId, assistantId, (m) => ({
        ...m,
        status: 'error',
        error: { kind: 'network', message: msg, retryable: true },
      }))
    }
  } finally {
    flushPendingDeltas()
    if (currentSessionId) {
      const sid = currentSessionId
      set((s) => {
        const next = { ...s.streaming }
        delete next[sid]
        return { streaming: next }
      })
      await loadSessionDetail(sid)
      await Promise.all([refreshSessions(), refreshCategories()])
    }
  }
}

export const sendMessage = (targetSessionId: string | null): boolean => {
  const draft = getDraft(targetSessionId)
  if (!isDraftReady(draft)) return false
  if (targetSessionId && get().streaming[targetSessionId]) return false

  const settings = useSettings.getState()
  const existing = targetSessionId ? get().sessionCache[targetSessionId] : undefined
  const providerId = existing?.providerId || settings.activeProviderId
  const modelId = existing?.modelId || settings.activeModelId

  const attachments = draft.attachments
    .filter((item) => item.status === 'ready' && item.attachment)
    .map((item) => ({
      id: item.attachment!.id,
      selectedPages: item.selectedPages,
    }))

  const payload = {
    sessionId: targetSessionId,
    content: draft.text.trim(),
    attachments,
    categoryId: targetSessionId ? undefined : get().activeCategoryId,
    providerId,
    modelId,
    thinking: settings.thinking,
    reasoningEffort: settings.reasoningEffort,
    webSearch: settings.webSearch,
    maxHistoryRounds: get().maxHistoryRounds,
  }

  clearDraft(targetSessionId)
  void consumeChatStream('/api/chat/send', payload, targetSessionId)
  return true
}

export const regenerateReply = (sessionId: string, messageId?: string) => {
  if (get().streaming[sessionId]) return
  const settings = useSettings.getState()
  const sess = get().sessionCache[sessionId]
  void consumeChatStream(
    '/api/chat/regenerate',
    {
      sessionId,
      messageId: messageId ?? null,
      providerId: sess?.providerId || settings.activeProviderId,
      modelId: sess?.modelId || settings.activeModelId,
      thinking: settings.thinking,
      reasoningEffort: settings.reasoningEffort,
      webSearch: settings.webSearch,
      maxHistoryRounds: get().maxHistoryRounds,
    },
    sessionId
  )
}

export const editMessage = (sessionId: string, messageId: string, content: string): boolean => {
  if (get().streaming[sessionId]) return false
  const settings = useSettings.getState()
  const sess = get().sessionCache[sessionId]
  void consumeChatStream(
    '/api/chat/edit',
    {
      sessionId,
      messageId,
      content: content.trim(),
      providerId: sess?.providerId || settings.activeProviderId,
      modelId: sess?.modelId || settings.activeModelId,
      thinking: settings.thinking,
      reasoningEffort: settings.reasoningEffort,
      webSearch: settings.webSearch,
      maxHistoryRounds: get().maxHistoryRounds,
    },
    sessionId
  )
  return true
}
