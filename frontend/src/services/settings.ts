import { create } from 'zustand'
import { backendApi, type AppSettings, type ModelItem, type ProviderItem } from './backend.js'

export type Locale = 'zh-CN' | 'en-US'
export type ThemePreference = 'light' | 'dark' | 'system'

type SettingsState = AppSettings & {
  loaded: boolean
  dataDir: string
  stepPlanConsoleUrl: string
  privacyNotice: string
  providers: ProviderItem[]
  secretStorage: string
  // 供上游兼容读取：当前激活供应商是否已配置 API Key（绝不存储明文 Key！）
  apiKey: string | null
}

const readPref = (key: string) => {
  try {
    return localStorage.getItem(key)
  } catch {
    return null
  }
}

const writePref = (key: string, value: string) => {
  try {
    localStorage.setItem(key, value)
  } catch {
    // ignore
  }
}

export const isChineseBrowser = (): boolean =>
  (typeof navigator === 'undefined' ? 'zh' : navigator.language).toLowerCase().startsWith('zh')

const initialTheme = (): ThemePreference => {
  const saved = readPref('stepchat:theme')
  return saved === 'light' || saved === 'dark' ? saved : 'system'
}

const initialLocale = (): Locale => {
  const saved = readPref('stepchat:locale')
  if (saved === 'zh-CN' || saved === 'en-US') return saved
  return isChineseBrowser() ? 'zh-CN' : 'en-US'
}

export const applyDisplayPrefs = (prefs: {
  fontSize: AppSettings['fontSize']
  contentWidth: AppSettings['contentWidth']
  codeWrap: boolean
}) => {
  if (typeof document === 'undefined') return
  const root = document.documentElement
  const fontScale = prefs.fontSize === 'small' ? '14px' : prefs.fontSize === 'large' ? '17px' : '15.5px'
  const widthMap =
    prefs.contentWidth === 'narrow' ? '720px' : prefs.contentWidth === 'wide' ? '1060px' : '840px'
  root.style.setProperty('--stepchat-font-size', fontScale)
  root.style.setProperty('--stepchat-content-width', widthMap)
  root.dataset.codeWrap = prefs.codeWrap ? 'true' : 'false'
}

export const useSettings = create<SettingsState>(() => ({
  loaded: false,
  locale: initialLocale(),
  themePreference: initialTheme(),
  fontSize: 'medium',
  contentWidth: 'standard',
  thinkingDefaultOpen: true,
  codeWrap: false,
  thinking: true,
  reasoningEffort: 'medium',
  webSearch: true,
  siderCollapsed: false,
  cacheLimitMb: 128,
  requestTimeoutSec: 180,
  autoTitleMode: 'local',
  maxAutoBackups: 5,
  contextBudgetRatio: 0.75,
  activeProviderId: 'stepfun-step-plan',
  activeModelId: 'step-5',
  zoteroDataDir: 'D:\\Zotero\\project',
  zoteroAttachmentBaseDir: '',
  dataDir: '',
  stepPlanConsoleUrl: 'https://platform.stepfun.com/step-plan',
  privacyNotice: '',
  providers: [],
  secretStorage: 'windows_credential_manager',
  apiKey: null,
}))

const computeHasActiveKey = (providers: ProviderItem[], activeProviderId: string): string | null => {
  const active = providers.find((p) => p.id === activeProviderId) ?? providers[0]
  return active?.hasApiKey ? 'configured' : null
}

export const refreshProviders = async () => {
  const res = await backendApi.listProviders()
  const activeProviderId = useSettings.getState().activeProviderId
  useSettings.setState({
    providers: res.providers,
    secretStorage: res.secretStorage,
    apiKey: computeHasActiveKey(res.providers, activeProviderId),
  })
  return res.providers
}

export const initSettings = async () => {
  const [settingsRes, providersRes] = await Promise.all([
    backendApi.getSettings(),
    backendApi.listProviders(),
  ])
  const s = settingsRes.settings
  writePref('stepchat:theme', s.themePreference)
  writePref('stepchat:locale', s.locale)
  applyDisplayPrefs(s)
  useSettings.setState({
    ...s,
    loaded: true,
    dataDir: settingsRes.dataDir,
    stepPlanConsoleUrl: settingsRes.stepPlanConsoleUrl,
    privacyNotice: settingsRes.privacyNotice,
    providers: providersRes.providers,
    secretStorage: providersRes.secretStorage,
    apiKey: computeHasActiveKey(providersRes.providers, s.activeProviderId),
  })
}

export const patchAppSettings = async (updates: Partial<AppSettings>) => {
  useSettings.setState((state) => {
    const next = { ...state, ...updates }
    if (updates.themePreference) writePref('stepchat:theme', updates.themePreference)
    if (updates.locale) writePref('stepchat:locale', updates.locale)
    applyDisplayPrefs(next)
    return {
      ...updates,
      apiKey: computeHasActiveKey(state.providers, next.activeProviderId),
    }
  })
  try {
    const res = await backendApi.patchSettings(updates)
    useSettings.setState((state) => ({
      ...res.settings,
      apiKey: computeHasActiveKey(state.providers, res.settings.activeProviderId),
    }))
  } catch (err) {
    console.error('保存设置失败:', err)
  }
}

export const setLocale = (locale: Locale) => void patchAppSettings({ locale })
export const setThemePreference = (themePreference: ThemePreference) =>
  void patchAppSettings({ themePreference })
export const setThinking = (thinking: boolean) => void patchAppSettings({ thinking })
export const setReasoningEffort = (reasoningEffort: string) =>
  void patchAppSettings({ reasoningEffort })
export const setWebSearch = (webSearch: boolean) => void patchAppSettings({ webSearch })
export const setSiderCollapsed = (siderCollapsed: boolean) =>
  void patchAppSettings({ siderCollapsed })
export const setActiveModel = (activeProviderId: string, activeModelId: string) =>
  void patchAppSettings({ activeProviderId, activeModelId })

export const getActiveModelInfo = (
  providers: ProviderItem[],
  providerId: string | null | undefined,
  modelId: string | null | undefined
): { provider?: ProviderItem; model?: ModelItem } => {
  const provider =
    providers.find((p) => p.id === providerId) ??
    providers.find((p) => p.isStepPlan) ??
    providers[0]
  if (!provider) return {}
  const model =
    provider.models.find((m) => m.modelId === modelId) ??
    provider.models.find((m) => m.isDefault) ??
    provider.models[0]
  return { provider, model }
}
