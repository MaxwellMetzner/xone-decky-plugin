import React, { useCallback, useEffect, useRef, useState } from 'react'
import { ButtonItem, PanelSectionRow } from '@decky/ui'
import { callable } from '@decky/api'
import { copyReportText } from './copy-report'
import { FaCheckCircle, FaExclamationTriangle, FaUsb } from 'react-icons/fa'
import { createReportGuard, statusRead, type PanelStatus, type Snapshot } from './health'

const labels = {
  usb: 'USB adapter',
  configuration: 'USB configuration',
  installation: 'Driver installation',
  module: 'Kernel module',
  binding: 'Driver binding',
  firmware: 'Firmware',
  radio: 'Radio',
  controllers: 'Controllers',
  input: 'Input devices',
  steam_input: 'Steam Input'
} as const

interface HistoryEntry {
  timestamp: string
  action: string
  stage: string
  status: string | null
  events: string[]
  usb: string
  controllers: string
}

interface HealthReport {
  snapshot?: Snapshot
  error?: string
  history_error?: string
  content?: string
  recent_events?: HistoryEntry[]
}
const getHealth = callable<[], HealthReport>('get_health_snapshot')
const exportDiagnostics = callable<[format: string], HealthReport>('export_diagnostics')

async function readReport (request: Promise<HealthReport>): Promise<HealthReport> {
  const report = await statusRead(request)
  const s = report.snapshot
  if (s == null || !Array.isArray(s.adapters) || !Array.isArray(s.kernel_events) ||
    Object.keys(labels).some(key => typeof s.layers?.[key]?.code !== 'string')) {
    throw new Error('Incomplete adapter status')
  }
  return report
}

export function useDiagnostics (revision: string, advanced: boolean): { report: HealthReport, busy: boolean, capture: () => Promise<void> } {
  const [report, setReport] = useState<HealthReport>({})
  const [busy, setBusy] = useState(true)
  const requests = useRef(createReportGuard())
  const capture = useCallback(async (): Promise<void> => {
    const guard = requests.current
    const token = guard.start()
    setBusy(true)
    try {
      if (!advanced) {
        const result = await readReport(getHealth())
        if (guard.current(token)) setReport(result)
        return
      }
      const result = await readReport(exportDiagnostics('text'))
      if (result.snapshot == null || result.content == null || result.content.length === 0) throw new Error('Incomplete export')
      if (guard.current(token)) setReport(result)
    } catch {
      if (!guard.current(token)) return
      if (!advanced) {
        setReport({ error: 'Could not check the adapter.' })
        return
      }
      try {
        const result = await readReport(getHealth())
        if (guard.current(token)) setReport({ ...result, error: result.error ?? 'Text export unavailable. Check again to retry.' })
      } catch {
        if (guard.current(token)) setReport({ error: 'Could not collect diagnostics. Check again to retry.' })
      }
    } finally {
      if (guard.current(token)) setBusy(false)
    }
  }, [advanced])
  useEffect(() => {
    const generation = requests.current
    void capture()
    const timer = setInterval(() => { void capture() }, 60000)
    return () => { clearInterval(timer); generation.start() }
  }, [capture, revision])
  return { report, busy, capture }
}

export function AdapterSummary ({ title, hint, tone }: PanelStatus): React.ReactElement {
  const Icon = tone === 'connected' ? FaCheckCircle : tone === 'warning' ? FaExclamationTriangle : FaUsb
  return (
    <PanelSectionRow>
      <div className='xone-status' data-tone={tone} role='status'>
        <Icon aria-hidden size={18} />
        <div>
          <strong>{title}</strong>
          {hint != null && <div className='xone-sub'>{hint}</div>}
        </div>
      </div>
    </PanelSectionRow>
  )
}

export function Diagnostics ({ report, busy, capture }: ReturnType<typeof useDiagnostics>): React.ReactElement {
  const { snapshot, content: text, recent_events: history } = report
  const receiveError = snapshot?.kernel_events.filter(event => event.code === 'DONGLE_RECEIVE_ERROR').at(-1)
  const wakeError = snapshot?.kernel_events.filter(event => event.code === 'DONGLE_RESUME_FAILED').at(-1)
  const [detail, setDetail] = useState<'events' | 'details' | null>(null)
  const expanded = detail === 'details'
  const showHistory = detail === 'events'
  const [copyStatus, setCopyStatus] = useState('')
  const [copying, setCopying] = useState(false)
  const panel = useRef<HTMLSpanElement>(null)
  useEffect(() => { setCopyStatus('') }, [snapshot?.snapshot_id])
  const copyReport = async (): Promise<void> => {
    if (panel.current == null || text == null || text.length === 0) return
    setCopying(true)
    try {
      await copyReportText(panel.current.ownerDocument, text)
      setCopyStatus('Diagnostic report copied.')
    } catch {
      setCopyStatus('Report ready. Gaming Mode could not write to the clipboard. The desktop collector can export a snapshot over SSH.')
    } finally {
      setCopying(false)
    }
  }
  return (
    <>
      {snapshot != null && (
        <PanelSectionRow>
          <div style={{ fontSize: '13px', lineHeight: 1.5 }}>
            Checked · {new Date(snapshot.timestamp).toLocaleTimeString()}
          </div>
        </PanelSectionRow>
      )}
      {report.error != null && <PanelSectionRow>{report.error}</PanelSectionRow>}
      {report.history_error != null && <PanelSectionRow>{report.history_error}</PanelSectionRow>}
      <PanelSectionRow>
        <ButtonItem layout='below' disabled={busy} onClick={() => { void capture() }}>Check adapter health</ButtonItem>
      </PanelSectionRow>
      <PanelSectionRow>
        <ButtonItem layout='below' disabled={busy || copying || text == null} onClick={() => { void copyReport() }}>
          <span ref={panel}>Copy diagnostic report</span>
        </ButtonItem>
      </PanelSectionRow>
      {copyStatus !== '' && <PanelSectionRow><div role='status'>{copyStatus}</div></PanelSectionRow>}
      <PanelSectionRow>
        <ButtonItem layout='below' onClick={() => setDetail(showHistory ? null : 'events')}>{showHistory ? 'Hide recent events' : 'Recent events'}</ButtonItem>
      </PanelSectionRow>
      {showHistory && (
        <PanelSectionRow>
          <div style={{ fontSize: '13px' }}>
            {history == null && 'History unavailable'}
            {history?.length === 0 && 'No events recorded'}
            {history?.map((event, i) => (
              <p key={i}>
                <strong>{new Date(event.timestamp).toLocaleString()}</strong><br />
                {[event.action, event.status ?? event.stage, ...event.events].join(' · ').replace(/_/g, ' ')}<br />
                {`${event.usb} · ${event.controllers}`.toLowerCase().replace(/_/g, ' ')}
              </p>
            ))}
          </div>
        </PanelSectionRow>
      )}
      <PanelSectionRow>
        <ButtonItem layout='below' onClick={() => setDetail(expanded ? null : 'details')}>{expanded ? 'Hide diagnostic details' : 'Diagnostic details'}</ButtonItem>
      </PanelSectionRow>
      {expanded && snapshot !== undefined && (
        <PanelSectionRow>
          <div style={{ fontSize: '13px' }}>
            <p>Observed {new Date(snapshot.timestamp).toLocaleTimeString()}</p>
            {(Object.keys(labels) as Array<keyof typeof labels>).map(key => {
              const layer = snapshot.layers[key]
              return (
                <p key={key}>
                  <strong>{labels[key]}</strong> · {layer.status.replace('_', ' ')}<br />
                  {layer.evidence}{layer.errno !== null && ` (errno ${layer.errno})`}
                </p>
              )
            })}
            {wakeError !== undefined && (
              <p><strong>Last wake error</strong><br />
                Failed while {wakeError.operation}, {wakeError.resume_ms} ms into normal resume (errno {wakeError.errno}).<br />
                Recorded {wakeError.since_boot_s.toFixed(1)} seconds after boot.
              </p>
            )}
            {receiveError !== undefined && (
              <p><strong>Last adapter receive error</strong><br />
                {receiveError.since_boot_s.toFixed(1)} seconds after boot (errno {receiveError.errno})
              </p>
            )}
          </div>
        </PanelSectionRow>
      )}
    </>
  )
}
