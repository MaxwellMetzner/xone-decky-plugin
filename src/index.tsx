import React, { useState, useEffect, useRef, useSyncExternalStore } from 'react'
import {
  ButtonItem,
  PanelSection,
  PanelSectionRow,
  ToggleField,
  staticClasses,
  Spinner,
  Navigation
} from '@decky/ui'
import {
  addEventListener,
  removeEventListener,
  callable,
  definePlugin,
  toaster
} from '@decky/api'
import { FaGamepad } from 'react-icons/fa'
import { createNoticeStore, type Notice } from './notices'
import { createRefreshGuard } from './refresh-guard'
import { updatePairingRecovery } from './pairing-recovery'

const noticeStore = createNoticeStore(() => localStorage)

function notify (title: string, body: string, duration = 5000, details?: string): void {
  noticeStore.add(title, body, details)
  toaster.toast({ title, body, duration })
}

function Message ({ notice }: { notice: Notice }): React.ReactElement {
  const [showDetails, setShowDetails] = useState(false)
  return (
    <div style={{ padding: '10px', border: '1px solid #8b929a', borderRadius: '6px', marginBottom: '8px' }}>
      <div style={{ fontWeight: 'bold' }}>{notice.title}</div>
      <div style={{ whiteSpace: 'pre-wrap', marginTop: '6px' }}>{notice.body}</div>
      {notice.details !== undefined && notice.details !== '' && (
        <>
          <ButtonItem layout='below' onClick={() => setShowDetails(!showDetails)}>
            {showDetails ? 'Hide' : 'Show'} diagnostic output
          </ButtonItem>
          {showDetails && <pre style={{ whiteSpace: 'pre-wrap', fontFamily: 'inherit', fontSize: '12px', marginBottom: 0 }}>{notice.details}</pre>}
        </>
      )}
      <ButtonItem layout='below' onClick={() => noticeStore.dismiss(notice.id)}>
        Dismiss
      </ButtonItem>
    </div>
  )
}

function Messages (): React.ReactElement {
  const notices = useSyncExternalStore(noticeStore.subscribe, noticeStore.getSnapshot)
  const storageError = useSyncExternalStore(noticeStore.subscribe, noticeStore.getStorageError)
  return (
    <PanelSection title='Messages & instructions'>
      {storageError !== null && (
        <PanelSectionRow>
          <div role='alert' style={{ padding: '10px', border: '1px solid #e6b450', borderRadius: '6px', marginBottom: '8px' }}>
            <strong>Messages are not safely saved</strong>
            <p style={{ marginBottom: 0 }}>{storageError}</p>
          </div>
        </PanelSectionRow>
      )}
      {notices.map(notice => (
        <PanelSectionRow key={notice.id}>
          <div role='status' aria-live='polite'><Message notice={notice} /></div>
        </PanelSectionRow>
      ))}
    </PanelSection>
  )
}

// Backend callable functions
const getInstallStatus = callable<
[],
{
  xone_installed: boolean
  xpad_installed: boolean
  fully_installed: boolean
  version: string
  error?: string
}
>('get_install_status')

const getPairingStatus = callable<
[],
{
  available: boolean
  pairing: boolean
  error?: string
  recovery_available?: boolean
}
>('get_pairing_status')

interface Controller {
  id: string
  battery: string
  firmware: string
}

const getControllers = callable<[], {
  available: boolean
  controllers: Controller[]
  error?: never
} | { error: string }>('get_controllers')

const identifyController = callable<[id: string], {
  success: boolean
  error?: string
}>('identify_controller')

const installDrivers = callable<
[],
{
  success: boolean
  error?: string
  output?: string
  reboot_required?: boolean
  message?: string
}
>('install_drivers')

const uninstallDrivers = callable<
[],
{
  success: boolean
  error?: string
  output?: string
}
>('uninstall_drivers')

const enablePairing = callable<
[],
{
  success: boolean
  error?: string
  recovery_available?: boolean
}
>('enable_pairing')

const disablePairing = callable<
[],
{
  success: boolean
  error?: string
  recovery_available?: boolean
}
>('disable_pairing')

const refreshDongle = callable<[], {
  success: boolean
  error?: string
  message?: string
}>('refresh_dongle')

const checkForUpdates = callable<
[],
{
  update_available: boolean
  latest_version?: string
  current_version?: string
  download_url?: string
  filename?: string
  file_exists?: boolean
  release_notes?: string
  error?: string
}
>('check_for_updates')

const downloadLatestRelease = callable<
[url: string],
{
  success: boolean
  path?: string
  error?: string
}
>('download_latest_release')

const applyUpdate = callable<[], { success: boolean, error?: string }>('apply_update')

function DriverControls (): React.ReactElement {
  const [isInstalled, setIsInstalled] = useState<boolean>(false)
  const [installStatusKnown, setInstallStatusKnown] = useState<boolean>(false)
  const [installStatusError, setInstallStatusError] = useState<string | null>(null)
  const [updateStatusError, setUpdateStatusError] = useState<string | null>(null)
  const [version, setVersion] = useState<string>('0.0.0')
  const [isLoading, setIsLoading] = useState<boolean>(true)
  const [isInstalling, setIsInstalling] = useState<boolean>(false)
  const [isUninstalling, setIsUninstalling] = useState<boolean>(false)
  const [pairingAvailable, setPairingAvailable] = useState<boolean>(false)
  const [pairingError, setPairingError] = useState<string | null>(null)
  const [pairingRecoveryAvailable, setPairingRecoveryAvailable] = useState<boolean>(false)
  const [isPairing, setIsPairing] = useState<boolean>(false)
  const [pairingLoading, setPairingLoading] = useState<boolean>(false)
  const [isRefreshingAdapter, setIsRefreshingAdapter] = useState<boolean>(false)
  const [controllers, setControllers] = useState<Controller[]>([])
  const [controllersAvailable, setControllersAvailable] = useState<boolean | null>(null)
  const [controllersError, setControllersError] = useState<string | null>(null)
  const [identifying, setIdentifying] = useState<string | null>(null)
  const [updateInfo, setUpdateInfo] = useState<{
    available: boolean
    version?: string
    url?: string
    filename?: string
    fileExists?: boolean
  }>({ available: false })
  const [isUpdating, setIsUpdating] = useState<boolean>(false)
  const isPairingActionInProgress = useRef<boolean>(false)
  const adapterRefresh = useRef(createRefreshGuard())
  const pairingRequestVersion = useRef<number>(0)
  const lastActionTime = useRef<number>(0)

  const refreshPairingStatus = async (): Promise<void> => {
    const requestVersion = ++pairingRequestVersion.current
    const adapterToken = adapterRefresh.current.token()
    try {
      const pairingStatus = await getPairingStatus()
      if (requestVersion !== pairingRequestVersion.current || !adapterRefresh.current.isCurrent(adapterToken) || isPairingActionInProgress.current) return
      setPairingAvailable(pairingStatus.available)
      setIsPairing(pairingStatus.pairing)
      setPairingError(pairingStatus.error ?? null)
      setPairingRecoveryAvailable(current => updatePairingRecovery(current, { kind: 'status', ...pairingStatus }))
    } catch (e) {
      if (requestVersion !== pairingRequestVersion.current || !adapterRefresh.current.isCurrent(adapterToken) || isPairingActionInProgress.current) return
      console.error('Error checking pairing status:', e)
      setPairingAvailable(false)
      setIsPairing(false)
      setPairingError(`Pairing status unavailable: ${String(e)}`)
    }
  }

  // Check status on mount
  useEffect(() => {
    const checkStatus = async (): Promise<void> => {
      try {
        const installStatus = await getInstallStatus()
        setIsInstalled(installStatus.fully_installed)
        setVersion(installStatus.version)
        setInstallStatusKnown(installStatus.error === undefined)
        setInstallStatusError(installStatus.error ?? null)
      } catch (e) {
        console.error('Error checking driver status:', e)
        setInstallStatusKnown(false)
        setInstallStatusError(`Driver status unavailable: ${String(e)}`)
      }
      if (!adapterRefresh.current.isRefreshing() && !isPairingActionInProgress.current) await refreshPairingStatus()
      try {
        // Check for updates
        const update = await checkForUpdates()
        setUpdateStatusError(update.error ?? null)
        if (update.update_available) {
          setUpdateInfo({
            available: true,
            version: update.latest_version,
            url: update.download_url,
            filename: update.filename,
            fileExists: update.file_exists
          })
        }
      } catch (e) {
        console.error('Error checking update status:', e)
        setUpdateStatusError(`Update status unavailable: ${String(e)}`)
      } finally {
        setIsLoading(false)
      }
    }

    void checkStatus()

    // Poll pairing status every second when plugin is open
    let polling = false
    const pollInterval = setInterval(() => {
      void (async () => {
        if (polling || adapterRefresh.current.isRefreshing() || isPairingActionInProgress.current || Date.now() - lastActionTime.current < 2000) {
          return
        }
        polling = true
        try {
          await refreshPairingStatus()
        } finally {
          polling = false
        }
      })()
    }, 1000)

    return () => clearInterval(pollInterval)
  }, [])

  useEffect(() => {
    let active = true
    let timer: ReturnType<typeof setTimeout>
    const refresh = async (): Promise<void> => {
      const adapterToken = adapterRefresh.current.token()
      try {
        if (adapterRefresh.current.isRefreshing()) return
        const result = await getControllers()
        if (!active || !adapterRefresh.current.isCurrent(adapterToken)) return
        if (result.error !== undefined) {
          setControllersError(result.error)
        } else {
          setControllers(result.controllers)
          setControllersAvailable(result.available)
          setControllersError(null)
        }
      } catch (e) {
        if (active && adapterRefresh.current.isCurrent(adapterToken)) setControllersError(String(e))
      } finally {
        if (active) timer = setTimeout(() => { void refresh() }, 3000)
      }
    }
    void refresh()
    return () => {
      active = false
      clearTimeout(timer)
    }
  }, [])

  const handleIdentify = async (id: string): Promise<void> => {
    setIdentifying(id)
    try {
      const result = await identifyController(id)
      if (!result.success) {
        notify('Controller identification failed', result.error ?? 'Unknown error')
      }
    } catch (e) {
      notify('Controller identification failed', String(e))
    } finally {
      setIdentifying(null)
    }
  }

  const handleInstall = async (): Promise<void> => {
    setIsInstalling(true)
    toaster.toast({ title: 'Xone Driver Manager', body: 'Installing drivers...', duration: 5000 })
    try {
      const result = await installDrivers()
      if (result.reboot_required === true) {
        notify('Reboot required', `${result.message ?? result.error ?? 'Kernel upgraded!'}\nReboot your Steam Deck, then open Xone Driver Manager and click Install to finish.`, 15000, result.output)
      } else if (result.success) {
        notify('Drivers installed', result.message ?? 'Drivers installed!', 5000, result.output)
        setIsInstalled(true)
        setInstallStatusKnown(true)
        setInstallStatusError(null)
        if (!adapterRefresh.current.isRefreshing() && !isPairingActionInProgress.current) await refreshPairingStatus()
      } else {
        notify('Installation failed', result.error ?? result.message ?? 'Installation failed', 8000, result.output)
      }
    } catch (e) {
      notify('Installation failed', String(e), 8000)
    } finally {
      setIsInstalling(false)
    }
  }

  const handleUninstall = async (): Promise<void> => {
    setIsUninstalling(true)
    toaster.toast({ title: 'Xone Driver Manager', body: 'Removing drivers...', duration: 3000 })
    try {
      const result = await uninstallDrivers()
      if (result.success) {
        notify('Drivers removed', 'Drivers removed', 5000, result.output)
        setIsInstalled(false)
        setInstallStatusKnown(true)
        setInstallStatusError(null)
        setPairingAvailable(false)
        setIsPairing(false)
        setPairingError(null)
        setPairingRecoveryAvailable(false)
      } else {
        notify('Uninstallation failed', result.error ?? 'Uninstallation failed', 8000, result.output)
      }
    } catch (e) {
      notify('Uninstallation failed', String(e), 8000)
    } finally {
      setIsUninstalling(false)
    }
  }

  const handlePairingToggle = async (enabled: boolean): Promise<void> => {
    if (isPairingActionInProgress.current || adapterRefresh.current.isRefreshing()) return
    setPairingLoading(true)
    isPairingActionInProgress.current = true
    pairingRequestVersion.current++
    lastActionTime.current = Date.now()
    try {
      const result = enabled ? await enablePairing() : await disablePairing()
      setPairingRecoveryAvailable(current => updatePairingRecovery(current, { kind: 'pairing', ...result }))
      if (result.success) {
        setIsPairing(enabled)
        if (enabled || !pairingRecoveryAvailable) setPairingError(null)
        notify(
          enabled ? 'Pairing Mode Enabled' : 'Pairing Mode Disabled',
          enabled ? 'Press pairing button on controller' : 'Pairing mode off',
          4000
        )
      } else {
        const error = result.error ?? 'Failed to change mode'
        setPairingError(error)
        notify('Pairing Error', error)
      }
    } catch (e) {
      notify('Pairing Error', String(e))
    } finally {
      setPairingLoading(false)
      isPairingActionInProgress.current = false
      lastActionTime.current = Date.now()
    }
  }

  const handleRefreshAdapter = async (): Promise<void> => {
    if (isPairingActionInProgress.current || isInstalling || isUninstalling || !adapterRefresh.current.begin()) return
    pairingRequestVersion.current++
    setIsRefreshingAdapter(true)
    try {
      const result = await refreshDongle()
      setPairingRecoveryAvailable(current => updatePairingRecovery(current, { kind: 'refresh', success: result.success }))
      if (result.success) {
        notify('Adapter refreshed', result.message ?? 'Retried the xone driver on the Xbox adapter.')
      } else {
        const details = [...new Set([result.error, result.message].filter((text): text is string => text !== undefined && text !== ''))].join('\n')
        notify('Adapter refresh failed', details !== '' ? details : 'Could not retry the xone driver on the Xbox adapter.')
      }
    } catch (e) {
      notify('Adapter refresh failed', String(e))
    } finally {
      adapterRefresh.current.end()
      setIsRefreshingAdapter(false)
      void refreshPairingStatus()
    }
  }

  const handleUpdate = async (): Promise<void> => {
    if (updateInfo.url === undefined || updateInfo.url === null) return
    setIsUpdating(true)
    try {
      // 1. Download if file doesn't exist locally
      if (updateInfo.fileExists !== true) {
        toaster.toast({ title: 'Xone Driver Manager', body: 'Downloading update...', duration: 3000 })
        const downloadResult = await downloadLatestRelease(updateInfo.url)
        if (!downloadResult.success) {
          notify('Download failed', downloadResult.error ?? 'Download failed')
          return
        }
      }

      // 2. Apply update
      const applyResult = await applyUpdate()
      if (applyResult.success) {
        notify('Update installed', 'The plugin is reloading. Reopen Xone Driver Manager if needed.')
        // 3. Refresh sidebar
        setTimeout(() => {
          Navigation.CloseSideMenus()
          setTimeout(() => {
            Navigation.OpenQuickAccessMenu(999)
          }, 500)
        }, 1500)
      } else {
        notify('Update failed', applyResult.error ?? 'Update failed')
      }
    } catch (e) {
      notify('Update failed', String(e))
    } finally {
      setIsUpdating(false)
    }
  }

  if (isLoading) {
    return (
      <PanelSection>
        <PanelSectionRow>
          <div style={{ display: 'flex', justifyContent: 'center', padding: '20px' }}>
            <Spinner />
          </div>
        </PanelSectionRow>
      </PanelSection>
    )
  }

  return (
    <PanelSection>
      <PanelSectionRow>
        <div style={{ fontWeight: 'bold', padding: '4px 0' }}>
          {controllersError !== null
            ? `Controllers unavailable: ${controllersError}`
            : controllersAvailable === null
              ? 'Checking wireless controllers...'
              : controllersAvailable
                ? `Wireless controllers: ${controllers.length}`
                : 'Wireless dongle not detected'}
        </div>
      </PanelSectionRow>
      {controllersError === null && controllersAvailable === true && controllers.length > 0 && (
        <PanelSectionRow>
          <div style={{ fontSize: '12px' }}>Controller numbering follows the current list order and may change.</div>
        </PanelSectionRow>
      )}
      {controllersError === null && controllersAvailable === true && controllers.map((controller, index) => (
        <PanelSectionRow key={controller.id}>
          <ButtonItem
            layout='below'
            label={`Controller ${index + 1}`}
            description={`Battery: ${controller.battery} | Firmware: ${controller.firmware}`}
            disabled={identifying !== null}
            onClick={() => { void handleIdentify(controller.id) }}
          >
            {identifying === controller.id ? 'Detecting...' : 'Detect'}
          </ButtonItem>
        </PanelSectionRow>
      ))}

      <PanelSectionRow>
        <ButtonItem
          layout='below'
          label={!installStatusKnown ? 'Driver status unavailable' : isInstalled ? 'Drivers installed' : 'Drivers not installed'}
          description={installStatusError ?? undefined}
          onClick={() => { void handleInstall() }}
          disabled={isInstalling || isUninstalling || isRefreshingAdapter}
        >
          {isInstalling ? 'Installing...' : !installStatusKnown ? 'Install / Reinstall' : isInstalled ? 'Reinstall' : 'Install'}
        </ButtonItem>
      </PanelSectionRow>

      {installStatusKnown && isInstalled && (
        <PanelSectionRow>
          <ButtonItem layout='below' label='Remove drivers' onClick={() => { void handleUninstall() }} disabled={isInstalling || isUninstalling || isRefreshingAdapter}>
            {isUninstalling ? 'Uninstalling...' : 'Uninstall'}
          </ButtonItem>
        </PanelSectionRow>
      )}

      {/* Pairing Toggle */}
      <PanelSectionRow>
        <ToggleField
          label='Dongle Pairing Mode'
          description={pairingError ?? (!pairingAvailable ? 'Dongle not detected' : isPairing ? 'Press pairing button on controller' : 'Enable to pair')}
          checked={isPairing}
          disabled={pairingLoading || isRefreshingAdapter || !pairingAvailable}
          onChange={(checked) => { void handlePairingToggle(checked) }}
        />
      </PanelSectionRow>
      {(!pairingAvailable || pairingRecoveryAvailable) && (
        <PanelSectionRow>
          <ButtonItem
            layout='below'
            label='Refresh adapter'
            description='Retries the Xbox adapter driver and may disconnect Xbox controllers. If Linux cannot identify the adapter, unplug and reconnect the adapter itself. Other USB devices are not reset.'
            disabled={isRefreshingAdapter || pairingLoading || isInstalling || isUninstalling}
            onClick={() => { void handleRefreshAdapter() }}
          >
            {isRefreshingAdapter ? 'Refreshing...' : 'Refresh adapter'}
          </ButtonItem>
        </PanelSectionRow>
      )}

      {/* Update Banner */}
      {updateStatusError !== null && (
        <PanelSectionRow>
          <div role='status'>{updateStatusError}</div>
        </PanelSectionRow>
      )}
      {updateInfo.available && (
        <PanelSectionRow>
          <div style={{
            padding: '12px',
            backgroundColor: 'rgba(92, 163, 43, 0.15)',
            border: '1px solid #5ba32b',
            width: '100%',
            borderRadius: '8px',
            marginTop: '8px'
          }}
          >
            <div style={{ fontWeight: 'bold', color: '#5ba32b', marginBottom: '8px' }}>
              Update Available (v{updateInfo.version ?? ''})
            </div>
            <ButtonItem layout='below' onClick={() => { void handleUpdate() }} disabled={isUpdating}>
              {isUpdating ? 'Updating...' : 'Download & Install Update'}
            </ButtonItem>
          </div>
        </PanelSectionRow>
      )}

      {/* Version footer */}
      <PanelSectionRow>
        <div style={{ textAlign: 'center', fontSize: '10px', color: '#888', padding: '10px 0', opacity: 0.6 }}>
          v{version}
        </div>
      </PanelSectionRow>
    </PanelSection>
  )
}

function Content (): React.ReactElement {
  return (
    <div className='xone-panel'>
      <style>
        {`
          .xone-panel, .xone-panel * {
            box-sizing: border-box;
            min-width: 0;
            max-width: 100%;
            overflow-wrap: anywhere;
            white-space: normal;
          }
          .xone-panel {
            width: 100%;
          }
        `}
      </style>
      <Messages />
      <DriverControls />
    </div>
  )
}

export default definePlugin(() => {
  const kernelUpdateListener = addEventListener<[string, string]>(
    'kernel_update_detected',
    () => notify('Drivers need reinstalling', 'Drivers need reinstalling after an OS update. Click Install in Xone Driver Manager to reinstall them.', 10000)
  )

  return {
    name: 'Xone Driver Manager',
    titleView: <div className={staticClasses.Title}>Xone Driver Manager</div>,
    content: <Content />,
    icon: <FaGamepad />,
    onDismount () {
      removeEventListener('kernel_update_detected', kernelUpdateListener)
    }
  }
})
