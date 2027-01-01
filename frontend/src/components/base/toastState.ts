import { create } from 'zustand'
import type { LinkedMessage } from '../../i18n/index.js'

export type ToastPayload =
  | LinkedMessage
  | string
  | { text: string; type?: 'error' }

type ToastState = { id: number; message: ToastPayload | null }

export const useToast = create<ToastState>(() => ({ id: 0, message: null }))

const DURATION = 3200
const LINK_DURATION = 5000
let timer = 0

export const showToast = (message: ToastPayload) => {
  window.clearTimeout(timer)
  useToast.setState((state) => ({ id: state.id + 1, message }))
  const hasLink = typeof message !== 'string' && 'link' in message && Boolean(message.link)
  timer = window.setTimeout(() => useToast.setState({ message: null }), hasLink ? LINK_DURATION : DURATION)
}
