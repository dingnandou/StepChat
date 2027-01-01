import { create } from 'zustand'
import { backendApi, type BackendAttachment } from '../backend.js'

export type DraftAttachment = {
  localId: string
  status: 'uploading' | 'ready' | 'error'
  name: string
  size: number
  isImage: boolean
  error?: string
  attachment?: BackendAttachment
  selectedPages: number[]
}

export type Draft = {
  text: string
  attachments: DraftAttachment[]
}

export const EMPTY_DRAFT: Draft = { text: '', attachments: [] }

type DraftState = {
  drafts: Map<string | null, Draft>
}

export const useDrafts = create<DraftState>(() => ({
  drafts: new Map(),
}))

export const getDraft = (sessionId: string | null): Draft =>
  useDrafts.getState().drafts.get(sessionId) ?? EMPTY_DRAFT

const updateDraft = (sessionId: string | null, updater: (draft: Draft) => Draft) => {
  useDrafts.setState((state) => {
    const drafts = new Map(state.drafts)
    const current = drafts.get(sessionId) ?? EMPTY_DRAFT
    const next = updater(current)
    if (!next.text && next.attachments.length === 0) {
      drafts.delete(sessionId)
    } else {
      drafts.set(sessionId, next)
    }
    return { drafts }
  })
}

export const setDraftText = (sessionId: string | null, text: string) =>
  updateDraft(sessionId, (d) => ({ ...d, text }))

export const appendDraftText = (sessionId: string | null, snippet: string) =>
  updateDraft(sessionId, (d) => {
    const trimmed = d.text.trim()
    const nextText = trimmed ? `${trimmed}\n\n${snippet}` : snippet
    return { ...d, text: nextText }
  })

export const removeDraftAttachment = (sessionId: string | null, localId: string) =>
  updateDraft(sessionId, (d) => ({
    ...d,
    attachments: d.attachments.filter((item) => item.localId !== localId),
  }))

export const setDraftAttachmentPages = (
  sessionId: string | null,
  attachmentId: string,
  pages: number[]
) =>
  updateDraft(sessionId, (d) => ({
    ...d,
    attachments: d.attachments.map((item) =>
      item.attachment?.id === attachmentId || item.localId === attachmentId
        ? { ...item, selectedPages: [...new Set(pages)].sort((a, b) => a - b) }
        : item
    ),
  }))

export const attachExistingToDraft = (
  sessionId: string | null,
  attachment: BackendAttachment,
  selectedPages: number[] = []
) =>
  updateDraft(sessionId, (d) => {
    const existing = d.attachments.find((item) => item.attachment?.id === attachment.id)
    if (existing) {
      const merged = [...new Set([...existing.selectedPages, ...selectedPages])].sort((a, b) => a - b)
      return {
        ...d,
        attachments: d.attachments.map((item) =>
          item.attachment?.id === attachment.id ? { ...item, selectedPages: merged } : item
        ),
      }
    }
    return {
      ...d,
      attachments: [
        ...d.attachments,
        {
          localId: attachment.id,
          status: 'ready',
          name: attachment.name,
          size: attachment.size,
          isImage: attachment.isImage,
          attachment,
          selectedPages,
        },
      ],
    }
  })

export const uploadDraftFiles = async (
  sessionId: string | null,
  files: File[]
): Promise<{ uploaded: BackendAttachment[]; error?: string }> => {
  if (files.length === 0) return { uploaded: [] }
  const placeholders: DraftAttachment[] = files.map((file, idx) => ({
    localId: `up-${Date.now()}-${idx}-${Math.random().toString(36).slice(2, 6)}`,
    status: 'uploading',
    name: file.name,
    size: file.size,
    isImage: file.type.startsWith('image/') || /\.(png|jpe?g|webp)$/i.test(file.name),
    selectedPages: [],
  }))

  updateDraft(sessionId, (d) => ({ ...d, attachments: [...d.attachments, ...placeholders] }))

  try {
    const res = await backendApi.uploadFiles(files)
    const uploaded = res.files
    updateDraft(sessionId, (d) => {
      let cursor = 0
      return {
        ...d,
        attachments: d.attachments.map((item) => {
          if (placeholders.some((p) => p.localId === item.localId)) {
            const att = uploaded[cursor++]
            if (att) {
              return {
                localId: att.id,
                status: att.parseStatus === 'error' ? 'error' : 'ready',
                name: att.name,
                size: att.size,
                isImage: att.isImage,
                error: att.parseError ?? undefined,
                attachment: att,
                selectedPages: [],
              }
            }
          }
          return item
        }),
      }
    })
    return { uploaded }
  } catch (err) {
    const msg = err instanceof Error ? err.message : '上传失败'
    updateDraft(sessionId, (d) => ({
      ...d,
      attachments: d.attachments.map((item) =>
        placeholders.some((p) => p.localId === item.localId)
          ? { ...item, status: 'error', error: msg }
          : item
      ),
    }))
    return { uploaded: [], error: msg }
  }
}

export const linkLocalDraftFiles = async (
  sessionId: string | null
): Promise<{ files: BackendAttachment[]; errors?: string[]; cancelled?: boolean }> => {
  const res = await backendApi.pickLocalFiles()
  if (res.cancelled || res.files.length === 0) {
    return res
  }
  for (const att of res.files) {
    attachExistingToDraft(sessionId, att)
  }
  return res
}

export const linkZoteroDraftItems = async (
  sessionId: string | null,
  attachmentItemIds: number[]
): Promise<{ files: BackendAttachment[]; errors: string[] }> => {
  const res = await backendApi.linkZoteroItems(attachmentItemIds)
  for (const att of res.files) {
    attachExistingToDraft(sessionId, att)
  }
  return res
}

export const clearDraft = (sessionId: string | null) => {
  useDrafts.setState((state) => {
    if (!state.drafts.has(sessionId)) return state
    const drafts = new Map(state.drafts)
    drafts.delete(sessionId)
    return { drafts }
  })
}

export const isDraftReady = (draft: Draft): boolean => {
  if (draft.attachments.some((item) => item.status === 'uploading' || item.status === 'error')) {
    return false
  }
  return draft.text.trim().length > 0 || draft.attachments.length > 0
}
