import React, { useState, useEffect, useRef, useSyncExternalStore } from 'react'
import {
  ButtonItem,
  DialogButton,
  Focusable,
  PanelSection,
  PanelSectionRow,
  staticClasses,
  ConfirmModal,
  showModal,
  Navigation
} from '@decky/ui'
import {
  addEventListener,
  removeEventListener,
  callable,
  definePlugin,
  toaster
} from '@decky/api'
import {
  FaGamepad, FaBatteryEmpty, FaBatteryQuarter, FaBatteryHalf, FaBatteryThreeQuarters, FaBatteryFull,
  FaChevronDown, FaChevronUp, FaStethoscope, FaEnvelope, FaTools, FaExclamationTriangle
} from 'react-icons/fa'
import { MdVibration } from 'react-icons/md'
import { createNoticeStore, type Notice } from './notices'
import { createRefreshGuard } from './refresh-guard'
import { updatePairingRecovery } from './pairing-recovery'
import { AdapterSummary, Diagnostics, useDiagnostics } from './diagnostics'
import { compactHealth, currentAdapter, refreshTitle, statusRead, type Adapter } from './health'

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

function Messages ({ notices, storageError }: { notices: Notice[], storageError: string | null }): React.ReactElement {
  return (
    <>
      {notices.length > 1 && (
        <PanelSectionRow>
          <ButtonItem layout='below' onClick={() => noticeStore.dismissAll()}>
            Dismiss all
          </ButtonItem>
        </PanelSectionRow>
      )}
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
    </>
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
  driver_version: string | null
  target_driver_version: string
  driver_update_available: boolean
  rollback_available: boolean
  update_channel: string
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
  name: string
  battery: string
  firmware: string
  input_available: boolean
  input_seen?: boolean
  input_silent?: boolean
}

function Battery ({ level }: { level: string }): React.ReactElement {
  const Icon = { critical: FaBatteryEmpty, low: FaBatteryQuarter, normal: FaBatteryHalf, high: FaBatteryThreeQuarters, full: FaBatteryFull }[level.toLowerCase()]
  return (
    <span className='xone-battery' style={Icon === FaBatteryQuarter || Icon === FaBatteryEmpty ? { color: '#ffca76' } : undefined}>
      {Icon != null && <Icon aria-label='Battery' size={18} />}
      {Icon == null ? 'Battery unknown' : level}
    </span>
  )
}

function CompactToggle ({ label, enabled, disabled, onClick }: {
  label: string
  enabled: boolean
  disabled?: boolean
  onClick: () => void
}): React.ReactElement {
  return (
    <DialogButton className='xone-compact-button xone-toggle' aria-pressed={enabled} disabled={disabled} onClick={onClick}>
      <span>{label}</span>
      <span className='xone-choice' data-on={enabled}>{enabled ? 'On' : 'Off'}</span>
    </DialogButton>
  )
}

const getControllers = callable<[], {
  available: boolean
  controllers: Controller[]
  stuck_slots?: string[]
  error?: never
} | { error: string }>('get_controllers')

const identifyController = callable<[id: string], {
  success: boolean
  code?: string
  error?: string
}>('identify_controller')

const resetAdapter = callable<[], {
  success: boolean
  error?: string
}>('reset_adapter')

const verifyDrivers = callable<[], { success: boolean, message?: string, error?: string }>('verify_drivers')

const installDrivers = callable<
[],
{
  success: boolean
  error?: string
  output?: string
  message?: string
}
>('install_drivers')

const uninstallDrivers = callable<
[],
{
  success: boolean
  error?: string
  output?: string
  message?: string
}
>('uninstall_drivers')

const rollbackDrivers = callable<[], {
  success: boolean
  error?: string
  output?: string
  message?: string
}>('rollback_drivers')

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

const refreshDongle = callable<[adapter: Adapter, bindOnly: boolean], {
  success: boolean
  code?: string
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

interface OperationStatus {
  active: boolean
  lifecycle_revision: string | null
  operation: { id: string, action: string, stage: string, started: string, finished: string | null, duration_ms?: number } | null
}
const getOperationStatus = callable<[], OperationStatus>('get_operation_status')

const sections = {
  Controllers: FaGamepad,
  Diagnostics: FaStethoscope,
  Drivers: FaTools,
  Messages: FaEnvelope
}
type Section = keyof typeof sections

function DriverControls (): React.ReactElement {
  const [isInstalled, setIsInstalled] = useState<boolean>(false)
  const [installStatusKnown, setInstallStatusKnown] = useState<boolean>(false)
  const [backendOperation, setBackendOperation] = useState<OperationStatus | null>(null)
  const [controlsOffline, setControlsOffline] = useState(false)
  const [advanced, setAdvanced] = useState(false)
  const [section, setSection] = useState<Section | null>(null)
  const [changes, setChanges] = useState(false)
  const manage = advanced && section === 'Drivers'
  const diagnostic = advanced && section === 'Diagnostics'
  const notices = useSyncExternalStore(noticeStore.subscribe, noticeStore.getSnapshot)
  const storageError = useSyncExternalStore(noticeStore.subscribe, noticeStore.getStorageError)
  const [driverVersion, setDriverVersion] = useState<string | null>(null)
  const [targetDriverVersion, setTargetDriverVersion] = useState<string>()
  const [driverUpdateAvailable, setDriverUpdateAvailable] = useState(false)
  const [rollbackAvailable, setRollbackAvailable] = useState(false)
  const [channel, setChannel] = useState<string>()
  const operation = backendOperation?.operation
  const health = useDiagnostics(`${backendOperation?.lifecycle_revision ?? ''}/${operation?.finished ?? ''}`, diagnostic)
  const snapshot = health.report.snapshot
  const latest = useRef(snapshot)
  latest.current = snapshot
  const adapter = currentAdapter(snapshot, Date.now())
  const boundKey = adapter != null && snapshot?.layers.binding.code === 'DRIVER_BOUND'
    ? `${adapter.port}/${adapter.device}/${adapter.inode}`
    : null
  useEffect(() => {
    let mounted = true
    let timer: ReturnType<typeof setTimeout>
    const poll = async (): Promise<void> => {
      try {
        const status = await statusRead(getOperationStatus())
        if (mounted) {
          setBackendOperation(status)
          setControlsOffline(false)
        }
      } catch {
        if (mounted) {
          setBackendOperation(null)
          setControlsOffline(true)
        }
      } finally {
        if (mounted) timer = setTimeout(() => { void poll() }, 1500)
      }
    }
    void poll()
    return () => { mounted = false; clearTimeout(timer) }
  }, [])
  const [checkingInstall, setCheckingInstall] = useState(true)
  const [installStatusError, setInstallStatusError] = useState<string | null>(null)
  const [updateStatusError, setUpdateStatusError] = useState<string | null>(null)
  const [version, setVersion] = useState<string>()
  const [isInstalling, setIsInstalling] = useState<boolean>(false)
  const [verifying, setVerifying] = useState(false)
  const [verification, setVerification] = useState<string | null>(null)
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
  const [stuckSlots, setStuckSlots] = useState<string[]>([])
  const [resettingAdapter, setResettingAdapter] = useState(false)
  const [rollingBack, setRollingBack] = useState(false)
  const [updateInfo, setUpdateInfo] = useState<{
    available: boolean
    version?: string
    url?: string
    filename?: string
    fileExists?: boolean
  }>({ available: false })
  const [isUpdating, setIsUpdating] = useState<boolean>(false)
  const backendBusy = backendOperation?.active !== false || pairingLoading || resettingAdapter || verifying || isInstalling || isUninstalling || rollingBack || isRefreshingAdapter || isUpdating
  const targetUnavailable = health.busy || adapter == null || snapshot?.layers.binding.code !== 'DRIVER_BOUND'
  const multiple = snapshot?.layers.usb.code === 'ADAPTER_AMBIGUOUS'
  const controllerImpact = controllersAvailable === true && controllersError === null
    ? `${controllers.length} wireless controller(s) currently detected.`
    : 'Wireless controller count unavailable.'
  const isPairingActionInProgress = useRef<boolean>(false)
  const adapterRefresh = useRef(createRefreshGuard())
  const pairingRequestVersion = useRef<number>(0)
  const lastActionTime = useRef<number>(0)

  const refreshPairingStatus = async (): Promise<void> => {
    const requestVersion = ++pairingRequestVersion.current
    const adapterToken = adapterRefresh.current.token()
    try {
      const pairingStatus = await statusRead(getPairingStatus())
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

  // Refresh driver metadata after a completed operation, including one started before opening the panel.
  const driverChange = operation?.action === 'install_drivers' || operation?.action === 'uninstall_drivers' || operation?.action === 'rollback_drivers' ? operation.finished : null
  useEffect(() => { setVerification(null); setChanges(false) }, [driverChange, manage])
  useEffect(() => {
    if (!manage) return
    let mounted = true
    setInstallStatusKnown(false)
    setCheckingInstall(true)
    const checkStatus = async (): Promise<void> => {
      try {
        const installStatus = await statusRead(getInstallStatus())
        if (!mounted) return
        setIsInstalled(installStatus.fully_installed)
        setVersion(installStatus.version)
        setDriverVersion(installStatus.driver_version)
        setTargetDriverVersion(installStatus.target_driver_version)
        setDriverUpdateAvailable(installStatus.driver_update_available)
        setRollbackAvailable(installStatus.rollback_available)
        setChannel(installStatus.update_channel)
        setInstallStatusKnown(installStatus.error === undefined)
        setInstallStatusError(installStatus.error ?? null)
      } catch (e) {
        if (!mounted) return
        console.error('Error checking driver status:', e)
        setInstallStatusKnown(false)
        setInstallStatusError(`Driver status unavailable: ${String(e)}`)
      } finally {
        if (mounted) setCheckingInstall(false)
      }
    }
    void checkStatus()
    return () => { mounted = false }
  }, [manage, driverChange])

  useEffect(() => {
    if (!manage) return
    let active = true
    const checkUpdates = async (): Promise<void> => {
      try {
        // Check for updates
        const update = await statusRead(checkForUpdates())
        if (!active) return
        setUpdateStatusError(update.error ?? null)
        if (!update.update_available) {
          setUpdateInfo({ available: false })
        } else {
          setUpdateInfo({
            available: true,
            version: update.latest_version,
            url: update.download_url,
            filename: update.filename,
            fileExists: update.file_exists
          })
        }
      } catch (e) {
        if (!active) return
        console.error('Error checking update status:', e)
        setUpdateStatusError(`Update status unavailable: ${String(e)}`)
      }
    }

    void checkUpdates()
    return () => { active = false }
  }, [manage])

  useEffect(() => {
    setPairingAvailable(false)
    setIsPairing(false)
    setPairingError(null)
    setPairingRecoveryAvailable(false)
    if (boundKey == null) return
    void refreshPairingStatus()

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

    return () => { pairingRequestVersion.current++; clearInterval(pollInterval) }
  }, [boundKey])

  useEffect(() => {
    setControllers([])
    setControllersError(null)
    setControllersAvailable(null)
    if (boundKey == null) return
    let active = true
    let timer: ReturnType<typeof setTimeout>
    const refresh = async (): Promise<void> => {
      const adapterToken = adapterRefresh.current.token()
      try {
        if (adapterRefresh.current.isRefreshing()) return
        const result = await statusRead(getControllers())
        if (!active || !adapterRefresh.current.isCurrent(adapterToken)) return
        if (result.error !== undefined) {
          setControllersError(result.error)
        } else {
          setControllers(result.controllers)
          setStuckSlots(result.stuck_slots ?? [])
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
  }, [boundKey])

  const handleIdentify = async (id: string): Promise<void> => {
    setIdentifying(id)
    try {
      const result = await identifyController(id)
      if (!result.success && result.code !== 'CONTROLLER_GONE') {
        notify('Controller identification failed', result.error ?? 'Unknown error')
      }
    } catch (e) {
      notify('Controller identification failed', String(e))
    } finally {
      setIdentifying(null)
    }
  }

  const handleResetAdapter = async (): Promise<void> => {
    setResettingAdapter(true)
    try {
      const result = await resetAdapter()
      if (result.success) {
        setStuckSlots([])
      } else {
        notify('Adapter reset failed', result.error ?? 'Unknown error')
      }
    } catch (e) {
      notify('Adapter reset failed', String(e))
    } finally {
      setResettingAdapter(false)
    }
  }

  const handleVerify = async (): Promise<void> => {
    setVerifying(true)
    setVerification(null)
    try {
      const result = await verifyDrivers()
      setVerification(result.success ? result.message ?? 'Driver checks passed.' : result.error ?? 'Driver check failed.')
    } catch {
      setVerification('Driver check unavailable. Check the plugin connection.')
    } finally {
      setVerifying(false)
    }
  }

  const handleInstall = async (): Promise<void> => {
    setVerification(null)
    setIsInstalling(true)
    toaster.toast({ title: 'Xone Driver Manager', body: 'Installing drivers...', duration: 5000 })
    try {
      const result = await installDrivers()
      if (result.success) {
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
    setVerification(null)
    setIsUninstalling(true)
    toaster.toast({ title: 'Xone Driver Manager', body: 'Removing drivers...', duration: 3000 })
    try {
      const result = await uninstallDrivers()
      if (result.success) {
        notify('Drivers removed', result.message ?? 'Drivers removed', 5000, result.output)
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

  const handleRollback = async (): Promise<void> => {
    setRollingBack(true)
    try {
      const result = await rollbackDrivers()
      if (result.success) {
        notify('Driver rollback complete', result.message ?? 'Previous driver restored.', 5000, result.output)
      } else {
        notify('Driver rollback failed', result.error ?? 'Rollback failed.', 8000, result.output)
      }
    } catch (e) {
      notify('Driver rollback failed', String(e), 8000)
    } finally {
      setRollingBack(false)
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

  const handleRefreshAdapter = async (bindOnly: boolean): Promise<void> => {
    if (adapter == null || adapter !== currentAdapter(latest.current, Date.now())) {
      notify('Connection changed', 'Check the adapter again before reconnecting.')
      return
    }
    if (isPairingActionInProgress.current || backendBusy || !adapterRefresh.current.begin()) return
    pairingRequestVersion.current++
    setIsRefreshingAdapter(true)
    try {
      const result = await refreshDongle(adapter, bindOnly)
      setPairingRecoveryAvailable(current => updatePairingRecovery(current, { kind: 'refresh', success: result.success }))
      const details = [...new Set([result.error, result.message].filter((text): text is string => text !== undefined && text !== ''))].join('\n')
      notify(refreshTitle(result.success, result.code), details !== '' ? details : 'Check adapter health and verify input in Steam.')
    } catch (e) {
      notify('Adapter refresh failed', String(e))
    } finally {
      adapterRefresh.current.end()
      setIsRefreshingAdapter(false)
      if (!bindOnly) void refreshPairingStatus()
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

  function confirmAction (label: string, impact: string, run: () => Promise<void>): void {
    showModal(
      <ConfirmModal
        strTitle={label}
        strDescription={impact}
        strOKButtonText={label}
        strCancelButtonText='Cancel'
        bDestructiveWarning
        onOK={() => { void run() }}
      />
    )
  }

  const elapsed = operation == null ? 0 : Math.max(0, Math.floor((operation.duration_ms ?? (Date.now() - Date.parse(operation.started))) / 1000))
  const listReady = boundKey != null && controllersAvailable === true && controllersError == null
  const showControllers = listReady && controllers.length > 0
  const canRecover = boundKey != null && pairingRecoveryAvailable && listReady && controllers.length === 0 && !isPairing &&
    snapshot?.layers.controllers.code === 'NO_CONTROLLER_CONNECTED' && snapshot.layers.input.code === 'NO_GAMEPAD' &&
    snapshot.layers.firmware.code === 'FIRMWARE_PRESENT'
  const slotStuck = listReady && stuckSlots.length > 0
  const status = compactHealth(snapshot, health.busy && snapshot == null, Date.now())
  if (controlsOffline && (status.tone === 'connected' || status.action === 'connect')) {
    status.tone = 'warning'
    status.title = 'Controls unavailable'
    status.hint = 'Reconnecting to Decky…'
    status.action = undefined
  } else if (status.tone === 'connected') {
    if (pairingError != null || controllersError != null || controllersAvailable === false) {
      status.tone = 'warning'
      status.title = pairingError != null ? 'Pairing unavailable' : 'Controller status unavailable'
      status.hint = canRecover ? 'See Diagnostics for driver recovery.' : 'Check the connection again.'
      status.action = 'check'
    } else if (slotStuck) {
      status.tone = 'warning'
      status.title = 'Controller can\'t reconnect'
      status.hint = 'The adapter is holding a stale controller slot.'
    } else if (listReady && !showControllers) {
      status.hint = 'No controllers on this adapter'
    }
  }

  function menu (name: Section, count?: number): React.ReactElement {
    const Icon = sections[name]
    const open = section === name
    const Arrow = open ? FaChevronUp : FaChevronDown
    return (
      <PanelSectionRow>
        <ButtonItem layout='below' onClick={() => setSection(open ? null : name)}>
          <span className='xone-menu'>
            <Icon aria-hidden size={15} />
            {name}{count != null && ` (${count})`}
            <Arrow aria-hidden size={11} />
          </span>
        </ButtonItem>
      </PanelSectionRow>
    )
  }

  return (
    <>
      <PanelSection title='Xbox Wireless'>
        <AdapterSummary {...status} />
        {operation != null && backendOperation?.active === true && (
          <PanelSectionRow>
            <div className='xone-sub' role='status'>{operation.action.replace(/_/g, ' ')} · {operation.stage.replace(/_/g, ' ')} · {elapsed}s</div>
          </PanelSectionRow>
        )}
        {status.action === 'check' && (
          <PanelSectionRow>
            <ButtonItem layout='below' disabled={health.busy} onClick={() => { void health.capture() }}>
              {health.busy ? 'Checking…' : 'Check again'}
            </ButtonItem>
          </PanelSectionRow>
        )}
        {status.action === 'drivers' && !manage && (
          <PanelSectionRow>
            <ButtonItem layout='below' onClick={() => { setAdvanced(true); setSection('Drivers') }}>Review drivers</ButtonItem>
          </PanelSectionRow>
        )}
        {status.action === 'connect' && adapter != null && (
          <PanelSectionRow>
            <ButtonItem
              layout='below' disabled={backendBusy || health.busy}
              onClick={() => confirmAction('Reconnect driver', `Connect xone to the Xbox adapter at USB ${adapter.port}, device ${adapter.device}? This may open pairing. If it fails, reconnect only the Xbox adapter.`, async () => await handleRefreshAdapter(true))}
            >
              {isRefreshingAdapter ? 'Connecting…' : 'Reconnect driver'}
            </ButtonItem>
          </PanelSectionRow>
        )}
        {slotStuck && status.tone === 'warning' && (
          <PanelSectionRow>
            <ButtonItem
              layout='below' disabled={backendBusy || targetUnavailable}
              onClick={() => confirmAction('Reset adapter', 'Restart the Xbox adapter driver to release the stuck slot. Every wireless controller turns off; turn them back on afterward.', handleResetAdapter)}
            >
              {resettingAdapter ? 'Resetting…' : 'Reset adapter'}
            </ButtonItem>
          </PanelSectionRow>
        )}
        {listReady && controllers.length > 0 && (
          <PanelSectionRow>
            <Focusable className='xone-controller-list' flow-children='column'>
              {controllers.map(controller => {
                const connection = /^gip(\d+)\.(\d+)$/.exec(controller.id)
                const name = connection == null
                  ? `Controller (${controller.id})`
                  : `Controller ${Number(connection[1]) + 1}${connection[2] === '0' ? '' : `.${connection[2]}`}`
                const model = controller.name === 'Unknown' ? name : `${name} · ${controller.name}`
                const lowBattery = ['low', 'critical'].includes(controller.battery.toLowerCase())
                const canRumble = controller.input_available && !lowBattery
                const rumbleBlocked = backendBusy || targetUnavailable || identifying !== null
                const rumble = (): void => { if (!rumbleBlocked) void handleIdentify(controller.id) }
                const icon = identifying === controller.id
                  ? <MdVibration size={16} aria-hidden />
                  : controller.input_silent === true
                    ? <FaExclamationTriangle className='xone-controller-warning' size={16} title='No input detected' role='img' aria-label='No input detected' />
                    : <FaGamepad size={16} aria-hidden />
                const tooltip = canRumble ? `${model} · Rumble` : lowBattery ? `${model} · Rumble is off at low battery` : model
                const content = (
                  <>
                    {icon}
                    <span className='xone-controller-name' title={tooltip}>{name}</span>
                    <Battery level={controller.battery} />
                  </>
                )
                // Rows stay enabled while busy: disabling a focused DialogButton drops gamepad focus.
                return canRumble
                  ? (
                    <DialogButton
                      className='xone-compact-button xone-controller'
                      key={controller.id}
                      aria-label={`Rumble ${name}`}
                      onClick={rumble}
                      onOptionsButton={(event) => {
                        if (event.detail.is_repeat === true) return
                        event.stopPropagation()
                        rumble()
                      }}
                    >
                      {content}
                    </DialogButton>
                    )
                  : (
                    <div className='xone-controller' key={controller.id}>
                      {content}
                    </div>
                    )
              })}
            </Focusable>
          </PanelSectionRow>
        )}
        {boundKey != null && pairingAvailable && (status.tone === 'connected' || isPairing) && (
          <PanelSectionRow>
            <CompactToggle
              label='Pairing mode'
              enabled={isPairing}
              disabled={backendBusy || targetUnavailable}
              onClick={() => { void handlePairingToggle(!isPairing) }}
            />
            {isPairing && <div className='xone-sub'>Hold the pairing button on your controller.</div>}
          </PanelSectionRow>
        )}
        <PanelSectionRow>
          <CompactToggle
            label='Advanced'
            enabled={advanced}
            onClick={() => { setAdvanced(!advanced); setSection(null) }}
          />
        </PanelSectionRow>
        {storageError != null && <PanelSectionRow><div role='alert' className='xone-sub'>Messages may not be saved.</div></PanelSectionRow>}
        {advanced && (
          <>
            {menu('Diagnostics')}
            {diagnostic && (
              <>
                {operation?.finished != null && <PanelSectionRow><div className='xone-sub'>Last action · {operation.action.replace(/_/g, ' ')} · {operation.stage.replace(/_/g, ' ')} · {elapsed}s</div></PanelSectionRow>}
                {controllersError != null && <PanelSectionRow>{controllersError}</PanelSectionRow>}
                {pairingError != null && <PanelSectionRow>{pairingError}</PanelSectionRow>}
                {canRecover && adapter != null && (
                  <PanelSectionRow>
                    <ButtonItem
                      layout='below'
                      disabled={backendBusy || health.busy}
                      onClick={() => confirmAction('Refresh adapter', `Disconnect and reconnect xone on USB ${adapter.port}, device ${adapter.device}. This can interrupt wireless input. ${controllerImpact}`, async () => await handleRefreshAdapter(false))}
                    >
                      {isRefreshingAdapter ? 'Refreshing…' : 'Refresh adapter'}
                    </ButtonItem>
                  </PanelSectionRow>
                )}
                <Diagnostics {...health} />
              </>
            )}
            {menu('Drivers')}
            {manage && (
              <>
                <PanelSectionRow>
                  <ButtonItem
                    layout='below'
                    label={checkingInstall ? 'Checking drivers…' : !installStatusKnown ? 'Driver status unavailable' : isInstalled ? 'Drivers installed' : 'Drivers not installed'}
                    description={installStatusError ?? 'Read-only check of driver files and firmware.'}
                    disabled={checkingInstall || backendBusy || health.busy}
                    onClick={() => { void handleVerify() }}
                  >
                    {verifying ? 'Verifying…' : 'Verify drivers'}
                  </ButtonItem>
                </PanelSectionRow>
                {verification != null && (
                  <PanelSectionRow><div role='status' className='xone-message'>{verification}</div></PanelSectionRow>
                )}
                <PanelSectionRow>
                  <ButtonItem layout='below' onClick={() => setChanges(!changes)}>
                    {changes ? 'Hide driver options' : 'Driver options'}
                  </ButtonItem>
                </PanelSectionRow>
                {changes && (
                  <>
                    <PanelSectionRow>
                      <div className='xone-sub'>
                        Plugin · {version ?? 'Unknown'} {snapshot?.plugin_commit?.slice(0, 7)}<br />
                        xone · {driverVersion ?? 'Version unavailable'}{driverUpdateAvailable && ` · Update to ${targetDriverVersion ?? 'pinned upstream'}`}<br />
                        Kernel · {snapshot?.kernel ?? 'Unknown'}<br />
                        Updates · {channel === 'development' ? 'Off (development)' : channel ?? 'Unknown'}
                      </div>
                    </PanelSectionRow>
                    <PanelSectionRow>
                      <ButtonItem
                        layout='below'
                        onClick={() => confirmAction(
                          !isInstalled ? 'Install drivers' : driverUpdateAvailable ? 'Update drivers' : 'Reinstall drivers',
                          `${driverUpdateAvailable ? `Update xone from ${driverVersion ?? 'the installed release'} to ${targetDriverVersion ?? 'the pinned upstream release'}. A rollback point will be saved. ` : ''}This may temporarily disable filesystem protection, install pinned upstream drivers and Microsoft firmware, and blacklist xpad and mt76x2u. Legacy controllers and USB Wi-Fi may stop working. Active conflicting drivers block installation. ${controllerImpact}`,
                          handleInstall
                        )}
                        disabled={!installStatusKnown || checkingInstall || backendBusy || multiple || health.busy}
                      >
                        {isInstalling ? 'Installing…' : !isInstalled ? 'Install drivers' : driverUpdateAvailable ? 'Update drivers' : 'Reinstall drivers'}
                      </ButtonItem>
                    </PanelSectionRow>
                    {rollbackAvailable && (
                      <PanelSectionRow>
                        <ButtonItem
                          layout='below'
                          onClick={() => confirmAction(
                            'Roll back drivers',
                            'Restore the previously verified xone release. This temporarily unloads wireless controller support. The installed xpad-noone driver remains unchanged.',
                            handleRollback
                          )}
                          disabled={checkingInstall || backendBusy || multiple || health.busy}
                        >
                          {rollingBack ? 'Rolling back…' : 'Roll back drivers'}
                        </ButtonItem>
                      </PanelSectionRow>
                    )}
                    {installStatusKnown && isInstalled && (
                      <PanelSectionRow>
                        <ButtonItem
                          layout='below'
                          onClick={() => confirmAction(
                            'Uninstall drivers',
                            `Unload and remove xone and xpad-noone for this kernel. This temporarily allows system writes and disconnects affected controllers. Firmware, sources and existing settings including unmanaged blacklists stay in place. ${controllerImpact}`,
                            handleUninstall
                          )}
                          disabled={checkingInstall || backendBusy || multiple || health.busy}
                        >
                          {isUninstalling ? 'Uninstalling…' : 'Uninstall drivers'}
                        </ButtonItem>
                      </PanelSectionRow>
                    )}
                  </>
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
                      <ButtonItem layout='below' onClick={() => { confirmAction('Update plugin', 'This replaces Xone Driver Manager and reloads the panel.', handleUpdate) }} disabled={backendBusy || multiple}>
                        {isUpdating ? 'Updating...' : 'Download & Install Update'}
                      </ButtonItem>
                    </div>
                  </PanelSectionRow>
                )}

              </>
            )}
            {(notices.length > 0 || storageError != null) && menu('Messages', notices.length)}
            {section === 'Messages' && <Messages notices={notices} storageError={storageError} />}
          </>
        )}
      </PanelSection>
    </>
  )
}

function Content (): React.ReactElement {
  return (
    <div className='xone-panel'>
      <style>
        {`
          .xone-panel, .xone-panel * {
            box-sizing: border-box;
            overflow-wrap: anywhere;
          }
          .xone-panel { width: 100%; }
          .xone-panel .xone-status, .xone-panel .xone-battery, .xone-panel .xone-menu {
            display: flex;
            align-items: center;
            gap: 9px;
            line-height: 1.35;
          }
          .xone-panel .xone-status {
            padding: 9px 11px;
            width: 100%;
            font-size: 15px;
            background: rgba(145,183,214,.1);
            border-radius: 6px;
            margin: 4px 0;
          }
          .xone-panel .xone-menu { width: 100%; text-align: left; }
          .xone-panel .xone-menu svg:last-child { margin-left: auto; opacity: .75; }
          .xone-panel .xone-status > svg, .xone-panel .xone-controller > svg { flex: none; color: #a6cee9; }
          .xone-panel .xone-status[data-tone=connected] { background: rgba(83,198,150,.11); }
          .xone-panel .xone-status[data-tone=warning] { background: rgba(238,173,71,.12); }
          .xone-panel .xone-status[data-tone=connected] > svg { color: #80daa4; }
          .xone-panel .xone-status[data-tone=warning] > svg { color: #ffca76; }
          .xone-panel .xone-sub, .xone-panel .xone-message { font-size: 13px; color: #d2dfec; margin-top: 3px; }
          .xone-panel .xone-compact-button {
            display: flex;
            align-items: center;
            gap: 6px;
            min-width: 0;
            min-height: 32px;
            margin: 0;
            padding: 4px 8px;
            border-radius: 4px;
            font-size: 14px;
            line-height: 1.2;
            text-align: left;
          }
          .xone-panel .xone-compact-button.xone-toggle { width: 100%; justify-content: space-between; margin-block-start: 8px; }
          .xone-panel .xone-controller-list { display: grid; grid-template-columns: minmax(0, 1fr); width: 100%; gap: 4px; }
          .xone-panel .xone-controller { display: grid; grid-template-columns: 16px minmax(0, 1fr) auto; align-items: center; gap: 6px; font-size: 14px; }
          .xone-panel div.xone-controller { padding: 4px 8px; }
          .xone-panel .xone-controller-list > button.xone-compact-button.xone-controller { display: grid; width: 100%; min-width: 0; max-width: none; min-height: 30px; }
          .xone-panel .xone-controller > .xone-controller-warning { color: #ffca76; }
          .xone-panel .xone-controller-name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
          .xone-panel .xone-battery { flex: none; margin-left: auto; gap: 4px; color: #d2dfec; font-size: 12px; white-space: nowrap; }
          .xone-panel .xone-choice {
            flex: none;
            font-size: 12px;
            color: #d2dfec;
          }
          .xone-panel .xone-choice[data-on="true"] {
            color: #80daa4;
          }
          .xone-panel .xone-message { padding: 6px 0; }
        `}
      </style>
      <DriverControls />
    </div>
  )
}

export default definePlugin(() => {
  const kernelUpdateListener = addEventListener<[string, string]>(
    'kernel_update_detected',
    () => notify('Drivers need reinstalling', 'Open Advanced → Drivers to review the SteamOS update.', 10000)
  )

  return {
    name: 'Xone Driver Manager',
    titleView: <div className={staticClasses.Title}>Xone</div>,
    content: <Content />,
    icon: <FaGamepad />,
    onDismount () {
      removeEventListener('kernel_update_detected', kernelUpdateListener)
    }
  }
})
