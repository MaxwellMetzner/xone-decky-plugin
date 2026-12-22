import { strict as assert } from 'node:assert'
import { test } from 'node:test'
import { adapterState, compactHealth, currentAdapter, createReportGuard, refreshTitle, statusRead } from '../src/health.ts'

test('a stalled read releases the panel and cannot replace the next result', async () => {
  const delayed = Promise.withResolvers()
  await assert.rejects(statusRead(delayed.promise, 5), /timed out/)
  const fresh = await statusRead(Promise.resolve('ready'))
  delayed.resolve('stale')
  assert.equal(fresh, 'ready')
})

const now = Date.parse('2026-12-11T16:00:00Z')
test('refresh reports the evidence reached without claiming wireless input works', () => {
  assert.equal(refreshTitle(false, 'REFRESH_INIT_FAILED'), 'Adapter startup failed')
  assert.equal(refreshTitle(false, 'REFRESH_UNCONFIRMED'), 'Adapter status unconfirmed')
  assert.equal(refreshTitle(false), 'Adapter refresh failed')
  assert.equal(refreshTitle(true, 'DRIVER_BOUND_UNVERIFIED'), 'Driver bound · check wireless input')
  assert.equal(refreshTitle(true), refreshTitle(true, 'DRIVER_BOUND_UNVERIFIED'))
  assert.equal(refreshTitle(true, 'INPUT_DEVICE_PRESENT'), 'Controller detected')
})

function snapshot () {
  return {
    timestamp: new Date(now).toISOString(),
    kernel_events: [],
    adapters: [{ port: '1-1.3', product: '02e6', device: 6, bus: 1, inode: 123 }],
    layers: {
      usb: { code: 'ADAPTER_PRESENT' },
      configuration: { code: 'USB_CONFIGURED' },
      module: { code: 'DRIVER_LOADED' },
      installation: { code: 'DRIVER_PRESENT' },
      binding: { code: 'DRIVER_BOUND' },
      radio: { status: 'unknown' },
      firmware: { code: 'FIRMWARE_PRESENT' },
      controllers: { code: 'NO_CONTROLLER_CONNECTED' },
      input: { code: 'NO_GAMEPAD' }
    }
  }
}

test('binding, controller presence and actual button input have distinct evidence', () => {
  const s = snapshot()
  assert.equal(adapterState(s).title, 'Adapter detected')
  s.layers.controllers.code = 'CONTROLLER_CONNECTED'
  s.layers.input.code = 'INPUT_DEVICE_MISSING'
  assert.equal(adapterState(s).title, 'Controller input unavailable')
  s.layers.input.code = 'INPUT_DEVICE_PRESENT'
  assert.match(adapterState(s).action, /Verify buttons/)
  s.layers.firmware.code = 'FIRMWARE_INIT_FAILED'
  assert.equal(adapterState(s).title, 'Wireless controller detected')
  assert.equal(compactHealth(s, false, now).action, undefined)
  s.layers.radio.status = 'failed'
  assert.match(adapterState(s).title, /communication failed/)
})

test('only a fresh detached interface can offer a bind', () => {
  const s = snapshot()
  s.layers.binding.code = 'UNBOUND'
  s.layers.controllers.code = 'STATUS_UNKNOWN'
  s.layers.input.code = 'STATUS_UNKNOWN'
  assert.equal(compactHealth(s, false, now).action, 'connect')
  assert.equal(compactHealth(s, true, now).action, undefined)
  assert.equal(compactHealth(s, false, now + 75000).action, 'check')
  for (const [layer, code] of [
    ['binding', 'OTHER_DRIVER_BOUND'], ['firmware', 'FIRMWARE_INIT_FAILED'],
    ['usb', 'ADAPTER_ABSENT'], ['usb', 'ADAPTER_AMBIGUOUS'], ['configuration', 'USB_NOT_AUTHORIZED'],
    ['module', 'DRIVER_NOT_LOADED'], ['controllers', 'CONTROLLER_CONNECTED'], ['input', 'INPUT_DEVICE_PRESENT']
  ]) {
    const modified = { ...s, layers: { ...s.layers, [layer]: { code } } }
    assert.equal(compactHealth(modified, false, now).action, 'check', code)
  }
  s.layers.installation.code = 'KERNEL_MISMATCH'
  assert.equal(compactHealth(s, false, now).action, 'drivers')
  s.adapters.push({ ...s.adapters[0], device: 7 })
  assert.equal(compactHealth(s, false, now).action, 'check')
})

test('failed wake and absent USB offer a read-only check', () => {
  const s = snapshot()
  s.layers.firmware.code = 'FIRMWARE_INIT_FAILED'
  for (const code of ['ADAPTER_PRESENT', 'ADAPTER_ABSENT']) {
    s.layers.usb.code = code
    const state = compactHealth(s, false, now)
    assert.equal(state.action, 'check')
    assert.match(state.hint, /only the Xbox adapter/)
  }
})

test('a wake error survives ready worker status without overriding current input evidence', () => {
  const s = snapshot()
  s.layers.radio = { code: 'INIT_READY', status: 'unknown' }
  s.kernel_events.push({ code: 'DONGLE_RESUME_FAILED', errno: 71, since_boot_s: 77 })
  assert.equal(adapterState(s).title, 'Wake error recorded')
  s.layers.controllers.code = 'CONTROLLER_CONNECTED'
  s.layers.input.code = 'INPUT_DEVICE_PRESENT'
  assert.equal(adapterState(s).title, 'Wireless controller detected')
  s.layers.radio = { code: 'INIT_FAILED', status: 'failed' }
  assert.equal(adapterState(s).title, 'Adapter initialization failed')
})

test('current initialization state distinguishes failed startup from an old log entry', () => {
  const s = snapshot()
  s.layers.firmware.code = 'FIRMWARE_INIT_FAILED'
  s.layers.radio = { code: 'INIT_FAILED', status: 'failed' }
  assert.equal(adapterState(s).title, 'Adapter initialization failed')
  for (const code of ['INIT_PENDING', 'INIT_STOPPING', 'INIT_UNAVAILABLE']) {
    s.layers.radio = { code, status: 'unknown', evidence: 'Wait' }
    assert.match(adapterState(s).action, /before pairing/)
  }
  s.layers.radio = { code: 'INIT_READY', status: 'unknown' }
  assert.equal(adapterState(s).title, 'Adapter detected')
  assert.match(adapterState(s).action, /Turn on a paired controller/)
})

test('absent, ambiguous, unavailable and stale observations cannot target device controls', () => {
  const s = snapshot()
  assert.equal(currentAdapter(s, now), s.adapters[0])
  s.layers.usb.code = 'ADAPTER_ABSENT'
  assert.match(adapterState(s).action, /only the Xbox adapter/)
  s.layers.usb.code = 'ADAPTER_PRESENT'
  for (const clock of [now - 1, now + 75000]) assert.equal(currentAdapter(s, clock), undefined)
  for (const code of ['ADAPTER_ABSENT', 'ADAPTER_AMBIGUOUS', 'STALE_OBSERVATION', 'PROBE_UNAVAILABLE']) {
    s.layers.usb.code = code
    assert.equal(currentAdapter(s, now), undefined)
    assert.notEqual(adapterState(s).title, 'Adapter detected')
  }
  s.layers.usb.code = 'ADAPTER_PRESENT'
  s.adapters.push({ ...s.adapters[0], device: 7 })
  assert.equal(currentAdapter(s, now), undefined)
})

test('late health reports cannot replace a newer observation after hotplug', async () => {
  const guard = createReportGuard()
  let shown
  async function observe (value) {
    const token = guard.start()
    const result = await value
    if (guard.current(token)) shown = result
  }
  const delayed = Promise.withResolvers()
  const old = observe(delayed.promise)
  await observe('disconnected')
  delayed.resolve('connected')
  await old
  assert.equal(shown, 'disconnected')
})

test('compact mode distinguishes adapter presence from input and warns on stale evidence', () => {
  const s = snapshot()
  for (const clock of [now - 1, now + 75000]) assert.equal(compactHealth(s, false, clock).tone, 'warning')
  assert.equal(compactHealth(s, true, now).tone, 'neutral')
  assert.equal(compactHealth(undefined, false, now).tone, 'warning')
  assert.deepEqual(compactHealth(s, false, now), { title: 'Adapter connected', tone: 'connected' })
  s.layers.controllers.code = 'CONTROLLER_CONNECTED'
  s.layers.input.code = 'INPUT_DEVICE_PRESENT'
  assert.equal(compactHealth(s, false, now).title, 'Adapter connected')
})

test('compact mode surfaces actionable faults before opening advanced mode', () => {
  for (const [layer, code] of [
    ['binding', 'UNBOUND'], ['installation', 'KERNEL_MISMATCH'], ['installation', 'DRIVER_MISSING'],
    ['usb', 'ADAPTER_ABSENT'], ['usb', 'ADAPTER_AMBIGUOUS'], ['radio', 'INIT_FAILED'],
    ['input', 'INPUT_DEVICE_MISSING'], ['firmware', 'FIRMWARE_INIT_FAILED'], ['firmware', 'FIRMWARE_MISSING']
  ]) {
    const s = snapshot()
    s.layers[layer].code = code
    const state = compactHealth(s, false, now)
    assert.equal(state.tone, 'warning', code)
    assert.ok(state.hint, code)
  }
})
