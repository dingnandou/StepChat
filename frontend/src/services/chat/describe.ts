import type { AssistantMessage } from './types.js'

export type Notice = {
  text: string
  presentation?: 'response'
  action?: 'apiKey' | 'topUp'
}

export const describeReply = (reply: AssistantMessage): Notice | null => {
  if (reply.status !== 'error' || !reply.error) {
    return null
  }
  const { kind, message } = reply.error
  if (kind === 'auth' || kind === 'payg_blocked') {
    return { text: message, action: 'apiKey' }
  }
  if (kind === 'quota' || kind === 'rate_limit') {
    return { text: message, action: 'topUp' }
  }
  return { text: message || '请求失败，请稍后重试。' }
}
