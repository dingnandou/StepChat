import type {
  BackendAttachment,
  MessageError,
  MessageUsage,
  ReplyBlock,
  SessionDetail,
  SessionSummary as BackendSessionSummary,
} from '../backend.js'

export type FileAttachment = BackendAttachment

type MessageBranch = {
  parentId?: string | null
  selectedChildId?: string | null
}

export type ThinkingPart = {
  type: 'thinking'
  thinking: string
  signature?: string
  startedAt?: number
  endedAt?: number
  elapsedSeconds?: number
}

export type TextPart = {
  type: 'text'
  text: string
  isTemplate?: boolean
}

export type ReplyStatus = 'pending' | 'streaming' | 'done' | 'stopped' | 'error'

export type UserMessage = MessageBranch & {
  id: string
  role: 'user'
  content: string
  files: FileAttachment[]
  createdAt: number
}

export type AssistantMessage = MessageBranch & {
  id: string
  role: 'assistant'
  createdAt: number
  providerId?: string | null
  modelId?: string | null
  thinking?: boolean
  reasoningEffort?: string | null
  status: ReplyStatus
  blocks: ReplyBlock[]
  stopReason?: string | null
  usage?: MessageUsage | null
  error?: MessageError | null
}

export type Message = UserMessage | AssistantMessage

export type Session = {
  id: string
  title: string
  categoryId?: string | null
  pinned: boolean
  archived: boolean
  providerId?: string | null
  modelId?: string | null
  contextSummary?: string | null
  createdAt: number
  updatedAt: number
  messages: Message[]
  rootMessageId?: string | null
  usageSummary?: SessionDetail['usageSummary']
}

export type SessionSummary = BackendSessionSummary

export const toSessionSummary = (session: SessionSummary): SessionSummary => ({
  id: session.id,
  title: session.title,
  categoryId: session.categoryId ?? null,
  pinned: Boolean(session.pinned),
  archived: Boolean(session.archived),
  providerId: session.providerId ?? null,
  modelId: session.modelId ?? null,
  createdAt: session.createdAt,
  updatedAt: session.updatedAt,
})
