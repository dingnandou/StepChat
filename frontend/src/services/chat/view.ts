import { translate } from '../../i18n/index.js'
import type { SearchBlock } from '../backend.js'
import type { AssistantMessage, ThinkingPart } from './types.js'

export type Source = {
  url: string
  title: string
  siteName: string
  publishedAt: string | null
  snippet: string | null
  siteIcon: string | null
  index: number
}

export type ThinkingStep = { type: 'thinking'; key: string; blocks: ThinkingPart[] }
export type Step = ThinkingStep

export type ReplyView = {
  steps: Step[]
  searches: SearchBlock[]
  answer: { markdown: string; text: string } | null
  sources: Source[]
  searchResults: Source[]
}

export const buildReplyView = (reply: AssistantMessage, _streaming: boolean): ReplyView => {
  const steps: Step[] = []
  const searches: SearchBlock[] = []
  const searchResults: Source[] = []
  const seenUrls = new Set<string>()
  let mergedThinking: ThinkingStep | null = null
  const textParts: string[] = []

  reply.blocks.forEach((block, index) => {
    if (block.type === 'thinking') {
      if (mergedThinking) {
        mergedThinking.blocks.push(block)
      } else if (block.thinking) {
        mergedThinking = { type: 'thinking', key: `thinking-${index}`, blocks: [block] }
        steps.push(mergedThinking)
      }
      return
    }
    if (block.type === 'search') {
      mergedThinking = null
      searches.push(block)
      for (const item of block.results ?? []) {
        const url = (item.url || '').trim()
        const key = url || `${item.title}-${searchResults.length}`
        if (seenUrls.has(key)) continue
        seenUrls.add(key)
        searchResults.push({
          url,
          title: item.title || url || '网页来源',
          siteName: item.siteName || '',
          publishedAt: item.publishedAt ?? null,
          snippet: item.snippet ?? null,
          siteIcon: null,
          index: searchResults.length + 1,
        })
      }
      return
    }
    if (block.type === 'text') {
      mergedThinking = null
      textParts.push(block.text)
    }
  })

  const fullText = textParts.join('')
  return {
    steps,
    searches,
    answer: fullText ? { markdown: fullText, text: fullText } : null,
    sources: searchResults,
    searchResults,
  }
}

export const getTotalThinkingSeconds = (steps: Step[], now: number) => {
  let total = 0
  for (const step of steps) {
    if (step.type === 'thinking') {
      for (const block of step.blocks) {
        if (block.elapsedSeconds !== undefined) {
          total += block.elapsedSeconds * 1000
          continue
        }
        if (block.startedAt === undefined) {
          return null
        }
        total += (block.endedAt ?? now) - block.startedAt
      }
    }
  }
  return Math.max(1, Math.round(total / 1000))
}

export const getAreaTitle = (
  view: ReplyView,
  streaming: boolean,
  now: number,
  hasResponse = view.answer !== null
) => {
  if (hasResponse) {
    const count = getTotalThinkingSeconds(view.steps, now)
    if (count === null) {
      return translate('thinkingSwitch')
    }
    return translate(count === 1 ? 'messageThinkDuration' : 'messageThinkDurationPlural', { count })
  }
  if (!streaming) {
    return translate('messageThinkStopped')
  }
  return translate('messageThinking')
}
