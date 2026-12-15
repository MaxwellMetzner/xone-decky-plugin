export interface Adapter {
  port: string
  product: string
  bus: number
  device: number
  inode: number
}

export interface Finding {
  status: 'healthy' | 'degraded' | 'failed' | 'unknown' | 'not_applicable'
  code: string
  evidence: string
  errno: number | null
}

export interface Snapshot {
  timestamp: string
  snapshot_id: string
  kernel: string
  plugin_commit: string | null
  adapters: Adapter[]
  layers: Record<string, Finding>
  kernel_events: Array<{ code: string, errno: number, since_boot_s: number, operation?: string, resume_ms?: number }>
  next_action: string
}

// A lost RPC response must not leave the panel busy forever. Use only for
// reads. Device operations stay owned by the backend until they finish.
export async function statusRead<T> (request: Promise<T>, timeout = 15000): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined
  try {
    const deadline = new Promise<never>((resolve, reject) => {
      timer = setTimeout(() => reject(new Error('Status check timed out')), timeout)
    })
    return await Promise.race([request, deadline])
  } finally {
    clearTimeout(timer)
  }
}

export function refreshTitle (success: boolean, code?: string): string {
  if (code === 'REFRESH_INIT_FAILED') return 'Adapter startup failed'
  if (code === 'REFRESH_UNCONFIRMED') return 'Adapter status unconfirmed'
  if (!success) return 'Adapter refresh failed'
  if (code === 'INPUT_DEVICE_PRESENT') return 'Controller detected'
  return 'Driver bound · check wireless input'
}

export function adapterState (snapshot: Snapshot): { title: string, action: string, normal?: boolean } {
  const { layers, adapters } = snapshot
  if (layers.usb.code === 'ADAPTER_ABSENT') {
    return { title: 'Adapter not detected', action: 'Plug in or reconnect only the Xbox adapter. Leave the dock connected.' }
  }
  if (layers.usb.code === 'ADAPTER_AMBIGUOUS') {
    return { title: 'Multiple adapters', action: 'Connect one Xbox adapter to use device controls.' }
  }
  if (layers.usb.code !== 'ADAPTER_PRESENT' || adapters.length !== 1) {
    return { title: 'Adapter status unknown', action: 'Check adapter health again.' }
  }
  if (layers.installation.code === 'DRIVER_MISSING') {
    return { title: 'Driver missing', action: 'Check the driver installation.' }
  }
  if (layers.installation.code === 'KERNEL_MISMATCH') {
    return { title: 'Driver needs attention', action: 'The driver doesn’t match this SteamOS kernel.' }
  }
  if (layers.binding.code !== 'DRIVER_BOUND') {
    if (layers.configuration?.code !== 'USB_CONFIGURED') {
      return { title: 'Check USB connection', action: layers.configuration?.evidence ?? 'Check the Xbox adapter.' }
    }
    return { title: 'Driver not connected', action: layers.binding.code === 'UNBOUND' ? 'USB sees the adapter. The driver is detached.' : layers.binding.evidence }
  }
  if (layers.radio.code === 'INIT_FAILED') {
    return { title: 'Adapter initialization failed', action: 'Review startup details in Diagnostics before pairing.' }
  }
  if (['INIT_PENDING', 'INIT_STOPPING', 'INIT_UNAVAILABLE'].includes(layers.radio.code)) {
    return { title: layers.radio.evidence, action: 'Wait and check adapter status again before pairing.' }
  }
  if (layers.radio.status === 'failed') {
    return { title: 'Adapter communication failed', action: 'Review the USB error in Diagnostics before refreshing.' }
  }
  if (layers.firmware.code === 'FIRMWARE_MISSING') {
    return { title: 'Firmware missing', action: 'Review the firmware finding in Diagnostics.' }
  }
  if (layers.input.code === 'INPUT_DEVICE_MISSING') {
    return { title: 'Controller input unavailable', action: 'Wait for the input device, then check again.' }
  }
  if (layers.controllers.code === 'CONTROLLER_CONNECTED' && layers.input.code === 'INPUT_DEVICE_PRESENT') {
    return { title: 'Wireless controller detected', normal: true, action: 'Linux input device present. Verify buttons in Steam.' }
  }
  if (layers.firmware.code === 'FIRMWARE_INIT_FAILED' && layers.radio.code !== 'INIT_READY') {
    return { title: 'Radio startup error recorded', action: 'Try your controller. If it won’t connect, replug only the Xbox adapter.' }
  }
  if (snapshot.kernel_events.some(event => event.code === 'DONGLE_RESUME_FAILED')) {
    return { title: 'Wake error recorded', action: 'Try a paired controller. If it won’t connect, replug only the Xbox adapter.' }
  }
  return { title: 'Adapter detected', normal: layers.controllers.code === 'NO_CONTROLLER_CONNECTED', action: layers.controllers.code === 'NO_CONTROLLER_CONNECTED' ? 'Turn on a paired controller to check wireless input.' : snapshot.next_action }
}

export interface PanelStatus {
  title: string
  hint?: string
  tone: 'neutral' | 'connected' | 'warning'
  action?: 'check' | 'drivers' | 'connect'
}

export function compactHealth (snapshot: Snapshot | undefined, busy: boolean, now: number): PanelStatus {
  if (busy) return { title: 'Checking adapter…', tone: 'neutral' }
  const age = snapshot == null ? NaN : now - Date.parse(snapshot.timestamp)
  if (snapshot == null || !(age >= 0 && age < 75000)) {
    return { title: 'Status unavailable', hint: 'Check the connection again.', tone: 'warning', action: 'check' }
  }
  const { title, action, normal } = adapterState(snapshot)
  if (normal === true) {
    return { title: 'Adapter connected', tone: 'connected' }
  }
  const { layers } = snapshot
  const target = currentAdapter(snapshot, now)
  const warning = { title, hint: action, tone: 'warning' as const }
  if (target != null && ['DRIVER_MISSING', 'KERNEL_MISMATCH'].includes(layers.installation.code)) {
    return { ...warning, action: 'drivers' }
  }
  // An unbound interface has no xone client tree. The backend checks for
  // clients, authorization and a changed binding again at the bind write.
  if (target != null && layers.binding.code === 'UNBOUND' && layers.configuration?.code === 'USB_CONFIGURED' &&
      layers.installation.code === 'DRIVER_PRESENT' && layers.module?.code === 'DRIVER_LOADED' &&
      layers.firmware.code === 'FIRMWARE_PRESENT' && layers.controllers.code === 'STATUS_UNKNOWN' &&
      layers.input.code === 'STATUS_UNKNOWN') {
    return { ...warning, action: 'connect' }
  }
  return { ...warning, action: 'check' }
}

export function currentAdapter (snapshot: Snapshot | undefined, now: number): Adapter | undefined {
  if (snapshot == null || snapshot.layers.usb.code !== 'ADAPTER_PRESENT' || snapshot.adapters.length !== 1) return
  const age = now - Date.parse(snapshot.timestamp)
  if (age >= 0 && age < 75000) return snapshot.adapters[0]
}

export function createReportGuard (): { start: () => number, current: (token: number) => boolean } {
  let generation = 0
  return {
    start: () => ++generation,
    current: token => token === generation
  }
}
