import { useTranslate } from '../../i18n/index.js'
import clsx from 'clsx'
import { memo, useEffect, useState, type ReactNode } from 'react'
import {
  IconChevronDownOutline14,
  IconChevronRightOutline14,
  IconThinkOutline16,
} from '../base/icons.js'
import type { AssistantMessage } from '../../services/chat/types.js'
import { getAreaTitle, type ReplyView, type Step } from '../../services/chat/view.js'
import { useSettings } from '../../services/settings.js'
import { Markdown } from '../markdown/Markdown.js'
import styles from './ReplyArea.module.css'
import './thinking.markdown.css'

const useTicker = (active: boolean, interval: number) => {
  const [tick, setTick] = useState(0)
  useEffect(() => {
    if (!active) return
    const timer = setInterval(() => setTick((value) => value + 1), interval)
    return () => clearInterval(timer)
  }, [active, interval])
  return tick
}

/** 思考过程折叠区：忠实还原 DeepSeek 思考时间线；不伪造未返回的思考过程 */
export const ReplyArea = memo(function ReplyArea({
  message,
  view,
  streaming,
  hasResponse,
}: {
  message: AssistantMessage
  view: ReplyView
  streaming: boolean
  hasResponse: boolean
}) {
  useTranslate()
  const defaultOpen = useSettings((s) => s.thinkingDefaultOpen)
  const [open, setOpen] = useState(() => (streaming ? true : defaultOpen))
  const titleActive = streaming && !hasResponse
  useTicker(titleActive, 1000)

  // 仅当 API 实际返回思考内容，或开启深度思考且正在流式等待首字时显示
  if (view.steps.length === 0 && !(message.thinking && streaming && !hasResponse)) {
    return null
  }
  const title = getAreaTitle(view, streaming, Date.now(), hasResponse)
  const stopped = !streaming && !hasResponse

  return (
    <div className={styles.area}>
      <div className={styles.title} onClick={() => setOpen((value) => !value)}>
        <span className={clsx(styles.titleIcon, stopped && styles.stoppedIcon)}>
          <IconThinkOutline16 />
        </span>
        <span className={clsx(styles.titleText, titleActive && styles.shimmer)}>{title}</span>
        {open ? <IconChevronDownOutline14 /> : <IconChevronRightOutline14 />}
      </div>
      {open && view.steps.length > 0 ? (
        <div className={styles.steps}>
          {view.steps.map((step, index) => (
            <StepItem
              key={step.key}
              step={step}
              message={message}
              streaming={streaming}
              isLast={index === view.steps.length - 1}
            />
          ))}
        </div>
      ) : null}
    </div>
  )
})

const StepItem = ({
  step,
  message,
  streaming,
  isLast,
}: {
  step: Step
  message: AssistantMessage
  streaming: boolean
  isLast: boolean
}) => {
  const lastBlock = step.blocks.at(-1)
  const thinking =
    streaming && lastBlock?.startedAt !== undefined && lastBlock.endedAt === undefined
  return (
    <ContentItem isLast={isLast} active={thinking}>
      <Markdown
        content={step.blocks.map((block) => block.thinking).join('')}
        loading={thinking}
        cacheKey={`${message.id}-${step.key}`}
        disableLink
      />
    </ContentItem>
  )
}

const ContentItem = ({
  children,
  active,
  isLast,
}: {
  children: ReactNode
  active: boolean
  isLast: boolean
}) => (
  <div className={clsx(styles.content, 'ds-think-content', isLast && styles.lastItem)}>
    <span className={styles.dot}>
      <span className={clsx(styles.dotInner, !active && styles.inactive)} />
    </span>
    {children}
  </div>
)
