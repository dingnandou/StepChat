import { create } from 'zustand'
import { useSettings } from '../../services/settings.js'

export type SettingsSection = 'general' | 'models' | 'usage' | 'storage'

export const useSettingsDialog = create(() => ({
  open: false,
  section: 'general' as SettingsSection,
}))

export const openSettings = (section: SettingsSection) =>
  useSettingsDialog.setState({ open: true, section })

export const closeSettings = () => useSettingsDialog.setState({ open: false })

export const ensureApiKey = () => {
  if (useSettings.getState().apiKey) {
    return true
  }
  openSettings('models')
  return false
}
