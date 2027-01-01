import clsx from 'clsx'
import { useEffect } from 'react'
import { useTranslate } from '../i18n/index.js'
import { useSettings } from '../services/settings.js'
import { useIsMobile, useMobileViewport, usePreventPageScroll } from './viewport.js'
import { initChat, selectSession, useChatStore } from '../services/chat/store.js'
import { SessionView } from '../components/session/SessionView.js'
import { MobileHeader } from '../components/session/MobileHeader.js'
import { Welcome } from '../components/session/Welcome.js'
import { SettingsDialog } from '../components/settings/SettingsDialog.js'
import { FilePreviewModal, useFilePreview } from '../components/files/FilePreviewModal.js'
import { ZoteroPickerModal } from '../components/files/ZoteroPickerModal.js'
import { Toast } from '../components/base/Toast.js'
import { Button } from '../components/base/Button.js'
import { CollapsedSider } from '../components/sider/CollapsedSider.js'
import { closeMobileSider } from '../components/sider/mobileSiderState.js'
import { MobileSider, Sider } from '../components/sider/Sider.js'
import styles from './App.module.css'

export const App = () => {
  const t = useTranslate()
  const isMobile = useIsMobile()
  const locale = useSettings((state) => state.locale)
  const siderCollapsed = useSettings((state) => state.siderCollapsed) && !isMobile
  const ready = useChatStore((state) => state.ready)
  const initError = useChatStore((state) => state.initError)
  const session = useChatStore((state) =>
    state.activeId !== null && Object.hasOwn(state.sessionCache, state.activeId)
      ? state.sessionCache[state.activeId]
      : undefined
  )
  const sessionLoadError = useChatStore((state) =>
    state.activeId === null ? false : state.sessionLoadErrors[state.activeId] === true
  )
  const frameRef = useMobileViewport(isMobile)
  const streaming = useChatStore((state) =>
    state.activeId === null ? false : Object.hasOwn(state.streaming, state.activeId)
  )
  const activeId = useChatStore((state) => state.activeId)
  const readerOpen = useFilePreview((state) => state.attachment !== null)

  usePreventPageScroll(isMobile)

  useEffect(() => {
    document.documentElement.lang = locale
  }, [locale])

  useEffect(closeMobileSider, [activeId, isMobile])

  useEffect(() => {
    void initChat()
  }, [])

  // 通过持久 SSE 长连接与本地后端保活：切到后台标签页再久也不受 Edge 定时器节流/休眠误退；
  // 真正关闭标签页时立即断开并触发后端约 8 秒后优雅退出（F5 刷新不会误退）。
  useEffect(() => {
    const clientId = `tab-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
    const payload = JSON.stringify({ clientId })
    const watchUrl = `/api/client/watch?clientId=${encodeURIComponent(clientId)}`
    let es: EventSource | null = null
    let closing = false

    const connect = () => {
      if (closing) return
      if (es && es.readyState !== EventSource.CLOSED) return
      try {
        es?.close()
      } catch {
        // ignore
      }
      es = new EventSource(watchUrl)
    }

    const disconnect = () => {
      closing = true
      try {
        es?.close()
      } catch {
        // ignore
      }
      es = null
      try {
        const blob = new Blob([payload], { type: 'application/json' })
        navigator.sendBeacon('/api/client/disconnect', blob)
      } catch {
        // ignore
      }
    }

    const onResume = () => {
      closing = false
      if (document.visibilityState === 'visible') {
        connect()
      }
    }

    connect()
    document.addEventListener('visibilitychange', onResume)
    window.addEventListener('pageshow', onResume)
    window.addEventListener('pagehide', disconnect)
    window.addEventListener('beforeunload', disconnect)
    return () => {
      document.removeEventListener('visibilitychange', onResume)
      window.removeEventListener('pageshow', onResume)
      window.removeEventListener('pagehide', disconnect)
      window.removeEventListener('beforeunload', disconnect)
      disconnect()
    }
  }, [])

  return (
    <>
      <div ref={frameRef} className={clsx(styles.frame, readerOpen && !isMobile && 'stepchat-split-open')}>
        {isMobile ? <MobileSider /> : siderCollapsed ? null : <Sider />}
        <main className={styles.main}>
          <div className={styles.content}>
            {siderCollapsed ? <CollapsedSider /> : null}
            {!ready || (activeId !== null && !session) ? (
              <div className={styles.loadingView}>
                {isMobile ? <MobileHeader /> : null}
                <div className={styles.loadingState} role="status" aria-live="polite">
                  <span>
                    {(!ready ? initError : sessionLoadError)
                      ? '无法连接 StepChat 本地后端服务，请确认后端已运行后重试。'
                      : t('sessionLoading')}
                  </span>
                  {(!ready ? initError : sessionLoadError) ? (
                    <Button
                      variant="outlined"
                      size="m"
                      onClick={() => {
                        if (!ready) {
                          void initChat()
                        } else if (activeId !== null) {
                          selectSession(activeId)
                        }
                      }}
                    >
                      {t('retry')}
                    </Button>
                  ) : null}
                </div>
              </div>
            ) : session ? (
              <SessionView
                session={session}
                streaming={streaming}
                siderCollapsed={siderCollapsed}
              />
            ) : (
              <Welcome />
            )}
          </div>
        </main>
        <FilePreviewModal />
      </div>
      <SettingsDialog />
      <ZoteroPickerModal />
      <Toast />
    </>
  )
}
