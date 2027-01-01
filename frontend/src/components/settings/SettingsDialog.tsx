import clsx from 'clsx'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import {
  IconDarkOutline16,
  IconDataOutline16,
  IconDownloadOutline16,
  IconFollowsystemOutline16,
  IconLightOutline16,
  IconSettingsOutline16,
  IconThinkOutline16,
  IconUploadOutline14,
} from '../base/icons.js'
import {
  backendApi,
  type BackupItem,
  type ProviderItem,
  type StorageStats,
  type UsageStats,
} from '../../services/backend.js'
import { formatSize } from '../../services/attachments.js'
import { initChat } from '../../services/chat/store.js'
import {
  patchAppSettings,
  refreshProviders,
  setLocale,
  setThemePreference,
  useSettings,
  type ThemePreference,
} from '../../services/settings.js'
import { useTranslate, type TranslationKey } from '../../i18n/index.js'
import { Button } from '../base/Button.js'
import { Modal } from '../base/Modal.js'
import { Select } from '../base/Select.js'
import { showToast } from '../base/toastState.js'
import { closeSettings, useSettingsDialog, type SettingsSection } from './settingsDialogState.js'
import styles from './Settings.module.css'

export const SettingsDialog = () => {
  const open = useSettingsDialog((state) => state.open)
  return open ? <SettingsContent /> : null
}

const SECTIONS: { value: SettingsSection; label: string; icon: ReactNode }[] = [
  { value: 'general', label: '通用与显示', icon: <IconSettingsOutline16 /> },
  { value: 'models', label: '模型与 API', icon: <IconThinkOutline16 /> },
  { value: 'usage', label: '额度与用量', icon: <IconDataOutline16 /> },
  { value: 'storage', label: '存储与备份', icon: <IconDownloadOutline16 /> },
]

const SettingsContent = () => {
  const [section, setSection] = useState<SettingsSection>(() => useSettingsDialog.getState().section)

  return (
    <Modal
      title="StepChat 设置"
      closable
      className={clsx(styles.dialog, 'stepchat-settings-dialog')}
      mainClassName={styles.dialogMain}
      onClose={closeSettings}
    >
      <div role="tablist" className={styles.navigation}>
        {SECTIONS.map((item) => (
          <button
            key={item.value}
            type="button"
            role="tab"
            aria-selected={section === item.value}
            className={clsx(styles.navItem, section === item.value && styles.navItemActive)}
            onClick={() => setSection(item.value)}
          >
            {item.icon}
            {item.label}
          </button>
        ))}
      </div>
      <div role="tabpanel" className={styles.content}>
        {section === 'general' ? <GeneralSection /> : null}
        {section === 'models' ? <ModelsSection /> : null}
        {section === 'usage' ? <UsageSection /> : null}
        {section === 'storage' ? <StorageSection /> : null}
      </div>
    </Modal>
  )
}

/* ==================== 1. 通用与显示 ==================== */

const themeOptions: { value: ThemePreference; label: TranslationKey; icon: ReactNode }[] = [
  { value: 'light', label: 'avatarMenuSettingsDialogThemeSelectLightOption', icon: <IconLightOutline16 /> },
  { value: 'dark', label: 'avatarMenuSettingsDialogThemeSelectDarkOption', icon: <IconDarkOutline16 /> },
  { value: 'system', label: 'avatarMenuSettingsDialogThemeSelectSystemOption', icon: <IconFollowsystemOutline16 /> },
]

const GeneralSection = () => {
  const t = useTranslate()
  const s = useSettings()

  return (
    <div className="stepchat-setting-stack">
      <div className={styles.theme}>
        {t('avatarMenuSettingsDialogThemeItemLabel')}
        <div role="radiogroup" className={styles.themeOptions}>
          {themeOptions.map((option) => (
            <button
              key={option.value}
              type="button"
              role="radio"
              aria-checked={s.themePreference === option.value}
              className={clsx(
                styles.themeOption,
                s.themePreference === option.value && styles.themeOptionSelected
              )}
              onClick={() => setThemePreference(option.value)}
            >
              {option.icon}
              {t(option.label)}
            </button>
          ))}
        </div>
      </div>

      <SettingRow label="界面语言">
        <Select
          ariaLabel="界面语言"
          value={s.locale}
          options={[
            { value: 'zh-CN', label: '简体中文' },
            { value: 'en-US', label: 'English' },
          ]}
          onChange={setLocale}
        />
      </SettingRow>

      <SettingRow label="字体大小">
        <Select
          ariaLabel="字体大小"
          value={s.fontSize}
          options={[
            { value: 'small', label: '偏小 (14px)' },
            { value: 'medium', label: '标准 (15.5px)' },
            { value: 'large', label: '偏大 (17px)' },
          ]}
          onChange={(v) => void patchAppSettings({ fontSize: v })}
        />
      </SettingRow>

      <SettingRow label="聊天内容宽度">
        <Select
          ariaLabel="聊天内容宽度"
          value={s.contentWidth}
          options={[
            { value: 'narrow', label: '紧凑 (720px)' },
            { value: 'standard', label: '标准 (840px)' },
            { value: 'wide', label: '宽屏 (1060px)' },
          ]}
          onChange={(v) => void patchAppSettings({ contentWidth: v })}
        />
      </SettingRow>

      <SettingRow label="历史消息中思考过程默认状态">
        <Select
          ariaLabel="思考过程默认展开或折叠"
          value={s.thinkingDefaultOpen ? 'open' : 'collapsed'}
          options={[
            { value: 'open', label: '默认展开' },
            { value: 'collapsed', label: '默认折叠' },
          ]}
          onChange={(v) => void patchAppSettings({ thinkingDefaultOpen: v === 'open' })}
        />
      </SettingRow>

      <SettingRow label="代码块自动换行">
        <Select
          ariaLabel="代码自动换行"
          value={s.codeWrap ? 'on' : 'off'}
          options={[
            { value: 'off', label: '横向滚动（默认）' },
            { value: 'on', label: '自动换行' },
          ]}
          onChange={(v) => void patchAppSettings({ codeWrap: v === 'on' })}
        />
      </SettingRow>

      <SettingRow label="API 请求超时时间（秒）">
        <input
          type="number"
          min={30}
          max={600}
          className="stepchat-input-sm"
          value={s.requestTimeoutSec}
          onChange={(e) => {
            const val = Math.max(30, Math.min(600, Number(e.target.value) || 180))
            void patchAppSettings({ requestTimeoutSec: val })
          }}
        />
      </SettingRow>

      <div className="stepchat-subcard">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
          <div style={{ minWidth: 0 }}>
            <div style={{ fontWeight: 500, fontSize: 13.5 }}>Zotero 7 文库数据目录（只读快照联动）</div>
            <div style={{ fontSize: 12.5, color: 'var(--dsr-text-secondary)', wordBreak: 'break-all', marginTop: 2 }}>
              {s.zoteroDataDir || '尚未配置（打开 Zotero 弹窗或点击自动检测即可自动识别）'}
            </div>
          </div>
          <div style={{ display: 'flex', gap: 6, flexShrink: 0 }}>
            <Button
              size="s"
              variant="outlined"
              onClick={async () => {
                try {
                  const res = await backendApi.autoDetectZotero()
                  if (res.found && res.dataDir) {
                    await patchAppSettings({
                      zoteroDataDir: res.dataDir,
                      ...(res.attachmentBaseDir ? { zoteroAttachmentBaseDir: res.attachmentBaseDir } : {}),
                    })
                    showToast({ text: `已自动检测到 Zotero 文库：${res.dataDir}` })
                  } else {
                    showToast({ text: res.message || '未检测到 Zotero 数据目录，请手动选择', type: 'error' })
                  }
                } catch (err) {
                  showToast({ text: err instanceof Error ? err.message : '自动检测失败', type: 'error' })
                }
              }}
            >
              自动检测
            </Button>
            <Button
              size="s"
              variant="outlined"
              onClick={async () => {
                const picked = await backendApi.pickDataDir()
                if (!picked.cancelled && picked.path) {
                  await patchAppSettings({ zoteroDataDir: picked.path })
                  showToast({ text: `已更新 Zotero 目录为 ${picked.path}` })
                }
              }}
            >
              选择目录
            </Button>
          </div>
        </div>
      </div>

      <div className="stepchat-info-box">
        <strong>隐私与数据传输说明：</strong>
        {s.privacyNotice ||
          '所有历史对话与论文均保存在本机；发起对话时仅将当前请求所需消息与相关片段发送至对应模型服务商。'}
      </div>
    </div>
  )
}

/* ==================== 2. 模型与 API ==================== */

const PROVIDER_TEMPLATES = [
  { name: 'DeepSeek 官方', baseUrl: 'https://api.deepseek.com/v1', modelId: 'deepseek-reasoner', displayName: 'DeepSeek R1' },
  { name: 'OpenAI', baseUrl: 'https://api.openai.com/v1', modelId: 'gpt-4o', displayName: 'GPT-4o' },
  { name: 'Google Gemini (OpenAI 兼容)', baseUrl: 'https://generativelanguage.googleapis.com/v1beta/openai', modelId: 'gemini-2.5-pro', displayName: 'Gemini 2.5 Pro' },
  { name: 'Kimi (月之暗面)', baseUrl: 'https://api.moonshot.cn/v1', modelId: 'moonshot-v1-128k', displayName: 'Kimi 128K' },
  { name: '智谱 GLM', baseUrl: 'https://open.bigmodel.cn/api/paas/v4', modelId: 'glm-4-plus', displayName: 'GLM-4 Plus' },
  { name: '通义千问 Qwen', baseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1', modelId: 'qwen-max', displayName: 'Qwen Max' },
]

const ModelsSection = () => {
  const providers = useSettings((s) => s.providers)
  const secretStorage = useSettings((s) => s.secretStorage)
  const [addingProv, setAddingProv] = useState(false)
  const [newProvName, setNewProvName] = useState('')
  const [newProvUrl, setNewProvUrl] = useState('')
  const [newProvKey, setNewProvKey] = useState('')
  const [newProvModelId, setNewProvModelId] = useState('')

  const handleAddProvider = async () => {
    if (!newProvName.trim() || !newProvUrl.trim()) {
      showToast({ text: '请填写供应商名称与 Base URL', type: 'error' })
      return
    }
    try {
      const created = await backendApi.createProvider({
        name: newProvName.trim(),
        baseUrl: newProvUrl.trim(),
        apiKey: newProvKey.trim() || undefined,
      })
      if (newProvModelId.trim()) {
        await backendApi.createModel(created.id, {
          modelId: newProvModelId.trim(),
          displayName: newProvModelId.trim(),
          contextWindow: 128000,
          maxOutputTokens: 8192,
          supportsVision: false,
          supportsReasoning: false,
          reasoningEfforts: [],
          supportsStream: true,
        })
      }
      await refreshProviders()
      setAddingProv(false)
      setNewProvName('')
      setNewProvUrl('')
      setNewProvKey('')
      setNewProvModelId('')
      showToast({ text: `已添加供应商「${created.name}」` })
    } catch (err) {
      showToast({ text: err instanceof Error ? err.message : '添加失败', type: 'error' })
    }
  }

  return (
    <div className="stepchat-setting-stack">
      <div className="stepchat-info-box">
        API Key 安全存储后端：
        <strong>
          {secretStorage === 'windows_credential_manager'
            ? 'Windows 凭据管理器（加密存储，前端不接触明文）'
            : '本地隔离密钥文件（前端不接触明文）'}
        </strong>
      </div>

      {providers.map((p) => (
        <ProviderCard key={p.id} provider={p} />
      ))}

      {addingProv ? (
        <div className="stepchat-subcard">
          <div style={{ fontWeight: 600, marginBottom: 8 }}>添加 OpenAI 兼容模型供应商</div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginBottom: 10 }}>
            {PROVIDER_TEMPLATES.map((tpl) => (
              <button
                key={tpl.name}
                type="button"
                className="stepchat-mini-btn"
                onClick={() => {
                  setNewProvName(tpl.name)
                  setNewProvUrl(tpl.baseUrl)
                  setNewProvModelId(tpl.modelId)
                }}
              >
                {tpl.name}
              </button>
            ))}
          </div>
          <div className="stepchat-form-grid">
            <input
              className="stepchat-input"
              placeholder="供应商名称（如 DeepSeek）"
              value={newProvName}
              onChange={(e) => setNewProvName(e.target.value)}
            />
            <input
              className="stepchat-input"
              placeholder="Base URL（如 https://api.xxx.com/v1）"
              value={newProvUrl}
              onChange={(e) => setNewProvUrl(e.target.value)}
            />
            <input
              className="stepchat-input"
              type="password"
              placeholder="API Key（保存在系统凭据管理器）"
              value={newProvKey}
              onChange={(e) => setNewProvKey(e.target.value)}
            />
            <input
              className="stepchat-input"
              placeholder="首个模型 ID（如 deepseek-chat）"
              value={newProvModelId}
              onChange={(e) => setNewProvModelId(e.target.value)}
            />
          </div>
          <div style={{ display: 'flex', gap: 8, marginTop: 10 }}>
            <Button size="s" onClick={() => void handleAddProvider()}>
              保存供应商
            </Button>
            <Button size="s" variant="outlined" onClick={() => setAddingProv(false)}>
              取消
            </Button>
          </div>
        </div>
      ) : (
        <Button size="m" variant="outlined" onClick={() => setAddingProv(true)}>
          + 添加其他厂商模型供应商（OpenAI 兼容）
        </Button>
      )}
    </div>
  )
}

const ProviderCard = ({ provider }: { provider: ProviderItem }) => {
  const [baseUrl, setBaseUrl] = useState(provider.baseUrl)
  const [apiKeyInput, setApiKeyInput] = useState('')
  const [testing, setTesting] = useState(false)
  const [saving, setSaving] = useState(false)
  const [testMsg, setTestMsg] = useState<{ ok: boolean; text: string } | null>(null)
  const [showAddModel, setShowAddModel] = useState(false)
  const [mId, setMId] = useState('')
  const [mName, setMName] = useState('')
  const [mCtx, setMCtx] = useState(128000)
  const [mMaxOut, setMMaxOut] = useState(8192)
  const [mVision, setMVision] = useState(false)
  const [mReason, setMReason] = useState(false)

  const handleSave = async () => {
    setSaving(true)
    try {
      await backendApi.updateProvider(provider.id, {
        baseUrl: baseUrl.trim(),
        apiKey: apiKeyInput.trim() || undefined,
      })
      setApiKeyInput('')
      await refreshProviders()
      showToast({ text: `已保存「${provider.name}」配置` })
    } catch (err) {
      showToast({ text: err instanceof Error ? err.message : '保存失败', type: 'error' })
    } finally {
      setSaving(false)
    }
  }

  const handleTest = async () => {
    setTesting(true)
    setTestMsg(null)
    try {
      const res = await backendApi.testProvider(provider.id, {
        baseUrl: baseUrl.trim(),
        apiKey: apiKeyInput.trim() || undefined,
        modelId: provider.models[0]?.modelId,
      })
      setTestMsg({ ok: true, text: res.message })
    } catch (err) {
      setTestMsg({ ok: false, text: err instanceof Error ? err.message : '连接测试失败' })
    } finally {
      setTesting(false)
    }
  }

  const handleAddModel = async () => {
    if (!mId.trim()) return
    try {
      await backendApi.createModel(provider.id, {
        modelId: mId.trim(),
        displayName: mName.trim() || mId.trim(),
        contextWindow: mCtx,
        maxOutputTokens: mMaxOut,
        supportsVision: mVision,
        supportsReasoning: mReason,
        reasoningEfforts: mReason ? ['low', 'medium', 'high'] : [],
        supportsStream: true,
      })
      await refreshProviders()
      setMId('')
      setMName('')
      setShowAddModel(false)
      showToast({ text: '已新增模型' })
    } catch (err) {
      showToast({ text: err instanceof Error ? err.message : '添加模型失败', type: 'error' })
    }
  }

  return (
    <div className="stepchat-subcard">
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
        <div>
          <strong>{provider.name}</strong>
          {provider.isStepPlan ? (
            <span className="stepchat-tag-blue" style={{ marginLeft: 8 }}>
              Step Plan 专属通道（禁止回退按量付费）
            </span>
          ) : null}
        </div>
        {!provider.isStepPlan ? (
          <button
            type="button"
            className="stepchat-mini-link danger"
            onClick={async () => {
              if (!window.confirm(`确定删除供应商「${provider.name}」及其模型吗？`)) return
              await backendApi.deleteProvider(provider.id)
              await refreshProviders()
            }}
          >
            删除供应商
          </button>
        ) : null}
      </div>

      <div className="stepchat-form-grid">
        <label className="stepchat-field-label">
          API Base URL
          <input
            className="stepchat-input"
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
          />
        </label>
        <label className="stepchat-field-label">
          API Key {provider.hasApiKey ? `（已保存：${provider.maskedApiKey}）` : '（未配置）'}
          <input
            className="stepchat-input"
            type="password"
            autoComplete="off"
            placeholder={provider.hasApiKey ? '留空保持当前密钥，或输入新 Key 覆盖' : '粘贴你的 API Key'}
            value={apiKeyInput}
            onChange={(e) => setApiKeyInput(e.target.value)}
          />
        </label>
      </div>

      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginTop: 10, alignItems: 'center' }}>
        <Button size="s" disabled={saving} onClick={() => void handleSave()}>
          {saving ? '保存中...' : '保存配置'}
        </Button>
        <Button size="s" variant="outlined" disabled={testing} onClick={() => void handleTest()}>
          {testing ? '测试中...' : '测试连接'}
        </Button>
        {provider.hasApiKey ? (
          <Button
            size="s"
            variant="dangerOutlined"
            onClick={async () => {
              if (!window.confirm(`确定清除「${provider.name}」的 API Key 吗？`)) return
              await backendApi.updateProvider(provider.id, { clearApiKey: true })
              await refreshProviders()
              showToast({ text: '已清除 API Key' })
            }}
          >
            清除 Key
          </Button>
        ) : null}
        <button
          type="button"
          className="stepchat-mini-btn"
          style={{ marginLeft: 'auto' }}
          onClick={() => setShowAddModel((v) => !v)}
        >
          + 添加模型
        </button>
      </div>

      {testMsg ? (
        <div
          style={{
            marginTop: 8,
            fontSize: 12.5,
            color: testMsg.ok ? '#15803d' : '#dc2626',
          }}
        >
          {testMsg.text}
        </div>
      ) : null}

      <div style={{ marginTop: 10, display: 'flex', flexDirection: 'column', gap: 4 }}>
        {provider.models.map((m) => (
          <div key={m.id} className="stepchat-model-row">
            <span>
              <strong>{m.displayName}</strong> <code>{m.modelId}</code> · 上下文{' '}
              {Math.round(m.contextWindow / 1000)}K · 输出 {Math.round(m.maxOutputTokens / 1000)}K
              {m.supportsVision ? ' · 视觉' : ''}
              {m.supportsReasoning ? ' · 深度思考' : ''}
            </span>
            {!m.isDefault ? (
              <button
                type="button"
                className="stepchat-mini-link danger"
                onClick={async () => {
                  await backendApi.deleteModel(m.id)
                  await refreshProviders()
                }}
              >
                移除
              </button>
            ) : null}
          </div>
        ))}
      </div>

      {showAddModel ? (
        <div style={{ marginTop: 10, paddingTop: 10, borderTop: '1px solid var(--dsr-border)' }}>
          <div className="stepchat-form-grid">
            <input className="stepchat-input" placeholder="模型 ID（必填）" value={mId} onChange={(e) => setMId(e.target.value)} />
            <input className="stepchat-input" placeholder="显示名称" value={mName} onChange={(e) => setMName(e.target.value)} />
            <input className="stepchat-input" type="number" placeholder="上下文长度" value={mCtx} onChange={(e) => setMCtx(Number(e.target.value) || 128000)} />
            <input className="stepchat-input" type="number" placeholder="最大输出 Token" value={mMaxOut} onChange={(e) => setMMaxOut(Number(e.target.value) || 8192)} />
          </div>
          <div style={{ display: 'flex', gap: 14, marginTop: 8, fontSize: 13 }}>
            <label><input type="checkbox" checked={mVision} onChange={(e) => setMVision(e.target.checked)} /> 支持图像输入</label>
            <label><input type="checkbox" checked={mReason} onChange={(e) => setMReason(e.target.checked)} /> 支持深度思考</label>
          </div>
          <div style={{ marginTop: 8, display: 'flex', gap: 8 }}>
            <Button size="s" onClick={() => void handleAddModel()}>确认添加</Button>
            <Button size="s" variant="outlined" onClick={() => setShowAddModel(false)}>取消</Button>
          </div>
        </div>
      ) : null}
    </div>
  )
}

/* ==================== 3. 额度与用量 ==================== */

const UsageSection = () => {
  const [usage, setUsage] = useState<UsageStats | null>(null)

  useEffect(() => {
    void backendApi.getUsage().then(setUsage).catch(() => {})
  }, [])

  if (!usage) return <div style={{ fontSize: 13 }}>正在统计本地用量...</div>

  return (
    <div className="stepchat-setting-stack">
      <div className="stepchat-info-box">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
          <strong>阶跃星辰 Step Plan 科研会员额度</strong>
          <a
            href={usage.stepPlanQuota.consoleUrl}
            target="_blank"
            rel="noreferrer"
            className="stepchat-mini-btn"
            style={{ textDecoration: 'none' }}
          >
            打开官方控制台查看 Credits ↗
          </a>
        </div>
        <div style={{ marginTop: 6, fontSize: 12.5 }}>{usage.stepPlanQuota.note}</div>
      </div>

      <div className="stepchat-stat-grid">
        <StatBox
          title="今日使用量"
          value={`${usage.today.totalTokens.toLocaleString()} Tokens`}
          sub={`请求 ${usage.today.requests} 次 · 输入 ${usage.today.promptTokens.toLocaleString()} / 输出 ${usage.today.completionTokens.toLocaleString()} / 缓存 ${usage.today.cachedTokens.toLocaleString()}`}
        />
        <StatBox
          title="本月使用量"
          value={`${usage.month.totalTokens.toLocaleString()} Tokens`}
          sub={`请求 ${usage.month.requests} 次 · 真实返回 ${usage.month.exactTokens.toLocaleString()} / 本地估算 ${usage.month.estimatedTokens.toLocaleString()}`}
        />
        <StatBox
          title="历史累计"
          value={`${usage.allTime.totalTokens.toLocaleString()} Tokens`}
          sub={`总请求 ${usage.allTime.requests} 次 · 累计缓存命中 ${usage.allTime.cachedTokens.toLocaleString()}`}
        />
      </div>

      {usage.byModelThisMonth.length > 0 ? (
        <div>
          <div style={{ fontWeight: 600, fontSize: 13.5, marginBottom: 6 }}>本月分模型用量统计</div>
          <table className="stepchat-table">
            <thead>
              <tr>
                <th>模型</th>
                <th>请求数</th>
                <th>输入</th>
                <th>输出</th>
                <th>缓存命中</th>
                <th>数据来源</th>
              </tr>
            </thead>
            <tbody>
              {usage.byModelThisMonth.map((row) => (
                <tr key={`${row.providerId}:${row.modelId}`}>
                  <td>{row.modelId}</td>
                  <td>{row.requests}</td>
                  <td>{row.promptTokens.toLocaleString()}</td>
                  <td>{row.completionTokens.toLocaleString()}</td>
                  <td>{row.cachedTokens.toLocaleString()}</td>
                  <td>{row.hasEstimated ? '含本地估算' : 'API 真实返回'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </div>
  )
}

/* ==================== 4. 存储与备份 ==================== */

const StorageSection = () => {
  const [stats, setStats] = useState<StorageStats | null>(null)
  const [backups, setBackups] = useState<BackupItem[]>([])
  const [busy, setBusy] = useState(false)
  const [cacheLimitMb, setCacheLimitMb] = useState(1024)
  const restoreInputRef = useRef<HTMLInputElement>(null)

  const refresh = async () => {
    const [s, b] = await Promise.all([backendApi.getStorageStats(), backendApi.listBackups()])
    setStats(s)
    setCacheLimitMb(s.cacheLimitMb)
    setBackups(b.backups)
  }

  useEffect(() => {
    void refresh()
  }, [])

  const runAction = async (fn: () => Promise<unknown>, successText: string) => {
    setBusy(true)
    try {
      await fn()
      await refresh()
      showToast({ text: successText })
    } catch (err) {
      showToast({ text: err instanceof Error ? err.message : '操作失败', type: 'error' })
    } finally {
      setBusy(false)
    }
  }

  const handleChangeDataDir = async () => {
    try {
      const picked = await backendApi.pickDataDir()
      if (picked.cancelled || !picked.path) return
      if (
        !window.confirm(
          `确定将数据目录安全迁移至以下新位置吗？\n\n${picked.path}\n\n系统会使用 SQLite 在线备份复制全部对话与附件并校验完整性，原目录将保留以防万一。`
        )
      ) {
        return
      }
      await runAction(
        async () => {
          await backendApi.migrateDataDir(picked.path)
          await initChat()
        },
        `数据目录已安全迁移至 ${picked.path}`
      )
    } catch (err) {
      showToast({ text: err instanceof Error ? err.message : '迁移失败', type: 'error' })
    }
  }

  const handleRestoreFile = async (file: File) => {
    if (
      !window.confirm(
        `确定从备份包「${file.name}」恢复数据吗？\n恢复前系统会自动为当前数据生成一份保护备份；API Key 保持不变。`
      )
    ) {
      return
    }
    await runAction(
      async () => {
        await backendApi.restoreBackup(file)
        await initChat()
      },
      '数据已成功恢复！'
    )
  }

  if (!stats) return <div style={{ fontSize: 13 }}>正在读取本地存储空间统计...</div>

  return (
    <div className="stepchat-setting-stack">
      <div className="stepchat-subcard">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
          <div>
            <div style={{ fontSize: 12.5, color: 'var(--dsr-text-secondary)' }}>当前本地数据目录</div>
            <div style={{ fontWeight: 600, fontSize: 13, wordBreak: 'break-all' }}>{stats.dataDir}</div>
            <div style={{ fontSize: 12, color: 'var(--dsr-text-secondary)', marginTop: 2 }}>
              总占用 {formatSize(stats.totalBytes)} · 所在磁盘剩余 {formatSize(stats.diskFreeBytes)} · 共{' '}
              {stats.sessionCount} 个对话、{stats.attachmentCount} 个附件（含 {stats.linkedAttachmentCount} 个 Zotero/本地引用）
            </div>
          </div>
          <Button size="s" variant="outlined" disabled={busy} onClick={() => void handleChangeDataDir()}>
            更改并迁移
          </Button>
        </div>
      </div>

      <table className="stepchat-table">
        <tbody>
          <tr><td>历史对话数据库 (SQLite)</td><td>{formatSize(stats.dbBytes)}</td><td>PDF 论文文件</td><td>{formatSize(stats.papersBytes)}</td></tr>
          <tr><td>图片附件</td><td>{formatSize(stats.imagesBytes)}</td><td>其他附件</td><td>{formatSize(stats.othersBytes)}</td></tr>
          <tr><td>论文解析索引文本</td><td>{formatSize(stats.parsedBytes)}</td><td>临时缓存 (LRU)</td><td>{formatSize(stats.cacheBytes)}</td></tr>
          <tr><td>轮转日志</td><td>{formatSize(stats.logsBytes)}</td><td>备份文件</td><td>{formatSize(stats.backupsBytes)}</td></tr>
        </tbody>
      </table>

      <SettingRow label="临时缓存上限（MB，超出自动 LRU 淘汰）">
        <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
          <input
            type="number"
            min={64}
            max={10240}
            className="stepchat-input-sm"
            value={cacheLimitMb}
            onChange={(e) => setCacheLimitMb(Number(e.target.value) || 1024)}
          />
          <Button
            size="s"
            variant="outlined"
            disabled={busy}
            onClick={() =>
              void runAction(
                () => patchAppSettings({ cacheLimitMb: Math.max(64, cacheLimitMb) }),
                '已更新缓存上限'
              )
            }
          >
            应用
          </Button>
        </div>
      </SettingRow>

      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
        <Button
          size="s"
          variant="outlined"
          disabled={busy}
          onClick={() =>
            void runAction(
              () => backendApi.clearCache(),
              '已清理临时缓存（历史对话与原始论文不受影响）'
            )
          }
        >
          清理临时缓存
        </Button>
        <Button
          size="s"
          variant="outlined"
          disabled={busy}
          onClick={() => {
            if (!window.confirm('确定清理所有未被任何对话引用的孤立附件吗？（本地只读引用原文件不会被删除）')) return
            void runAction(() => backendApi.cleanOrphans(), '已清理无引用附件')
          }}
        >
          清理无引用附件
        </Button>
        <Button
          size="s"
          variant="outlined"
          disabled={busy}
          onClick={() => void runAction(() => backendApi.clearLogs(), '已清理过期日志')}
        >
          删除过期日志
        </Button>
        <Button
          size="s"
          variant="outlined"
          disabled={busy}
          onClick={() => void runAction(() => backendApi.vacuumDb(), '已完成 SQLite 数据库空间整理')}
        >
          整理数据库空间
        </Button>
      </div>

      <div className="stepchat-subcard">
        <div style={{ fontWeight: 600, marginBottom: 8 }}>备份、恢复与批量导出（默认不含 API Key）</div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
          <Button
            size="s"
            disabled={busy}
            onClick={() => void runAction(() => backendApi.createBackup(), '已生成完整 ZIP 备份')}
          >
            <IconDownloadOutline16 /> 生成完整 ZIP 备份
          </Button>
          <Button
            size="s"
            variant="outlined"
            disabled={busy}
            onClick={() => restoreInputRef.current?.click()}
          >
            <IconUploadOutline14 /> 从 ZIP 恢复备份
          </Button>
          <input
            ref={restoreInputRef}
            type="file"
            accept=".zip"
            hidden
            onChange={(e) => {
              const file = e.target.files?.[0]
              e.target.value = ''
              if (file) void handleRestoreFile(file)
            }}
          />
          <Button
            size="s"
            variant="outlined"
            onClick={() => window.open('/api/backup/export-conversations?format=md', '_blank')}
          >
            批量导出 Markdown
          </Button>
          <Button
            size="s"
            variant="outlined"
            onClick={() => window.open('/api/backup/export-conversations?format=json', '_blank')}
          >
            批量导出 JSON
          </Button>
        </div>

        {backups.length > 0 ? (
          <div style={{ marginTop: 10, display: 'flex', flexDirection: 'column', gap: 4 }}>
            {backups.map((b) => (
              <div key={b.filename} className="stepchat-model-row">
                <span>
                  {b.filename} · {formatSize(b.sizeBytes)}
                </span>
                <a
                  href={`/api/backup/download/${encodeURIComponent(b.filename)}`}
                  className="stepchat-mini-link"
                >
                  下载
                </a>
              </div>
            ))}
          </div>
        ) : null}
      </div>
    </div>
  )
}

const SettingRow = ({ label, children }: { label: string; children: ReactNode }) => (
  <div className={clsx(styles.cell, styles.row)}>
    <div className={styles.text}>
      <div className={styles.label}>{label}</div>
    </div>
    {children}
  </div>
)

const StatBox = ({ title, value, sub }: { title: string; value: string; sub: string }) => (
  <div className="stepchat-subcard">
    <div style={{ fontSize: 12, color: 'var(--dsr-text-secondary)' }}>{title}</div>
    <div style={{ fontSize: 18, fontWeight: 600, margin: '4px 0' }}>{value}</div>
    <div style={{ fontSize: 12, color: 'var(--dsr-text-secondary)' }}>{sub}</div>
  </div>
)
