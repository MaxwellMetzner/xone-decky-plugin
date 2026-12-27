import { strict as assert } from 'node:assert'
import { test } from 'node:test'
import { createNoticeStore } from '../src/notices.ts'
import { createRefreshGuard } from '../src/refresh-guard.ts'

function memoryStorage () {
  let value = null
  return {
    getItem: () => value,
    setItem: (_key, next) => { value = next }
  }
}

test('dismissal removes only the chosen message from storage and permits the same outcome again', () => {
  const storage = memoryStorage()
  const store = createNoticeStore(() => storage)
  store.add('Reboot required', 'Reboot, then install again.', 'gpg: key import failed\nRetry instructions')
  const notice = store.getSnapshot()[0]
  store.add('Another message', 'Keep this')
  assert.equal(createNoticeStore(() => storage).getSnapshot()[1].details, notice.details)
  store.dismiss(notice.id)
  const restored = createNoticeStore(() => storage).getSnapshot()
  assert.deepEqual(restored.map(message => message.title), ['Another message'])
  assert.doesNotMatch(storage.getItem(), /Reboot required|gpg: key import failed/)
  store.add('Reboot required', notice.body, notice.details)
  assert.equal(store.getSnapshot().length, 2)
  assert.equal(store.getSnapshot()[0].details, notice.details)
})

test('dismiss all clears active messages and storage', () => {
  const storage = memoryStorage()
  const store = createNoticeStore(() => storage)
  store.add('One', 'First')
  store.add('Two', 'Second')
  store.dismissAll()
  assert.deepEqual(store.getSnapshot(), [])
  assert.deepEqual(createNoticeStore(() => storage).getSnapshot(), [])
})

test('legacy acknowledged messages are removed and all active messages are migrated', () => {
  const storage = memoryStorage()
  const active = Array.from({ length: 25 }, (_, id) => ({ id, title: `Active ${id}`, body: 'Keep', dismissed: false }))
  const old = { id: 100, title: 'Acknowledged', body: 'Remove', details: 'Old diagnostics', dismissed: true }
  storage.setItem('xone-decky.messages.v1', JSON.stringify([old, ...active]))
  const store = createNoticeStore(() => storage)
  assert.deepEqual(store.getSnapshot().map(message => message.id), active.map(message => message.id))
  const saved = JSON.parse(storage.getItem())
  assert.equal(saved.length, 25)
  assert.ok(saved.every(message => !('dismissed' in message)))
  assert.doesNotMatch(storage.getItem(), /Acknowledged|Old diagnostics/)
  assert.deepEqual(createNoticeStore(() => storage).getSnapshot(), store.getSnapshot())
})

test('adapter refresh blocks duplicate actions and invalidates in-flight poll results', () => {
  const guard = createRefreshGuard()
  const oldPairingPoll = guard.token()
  const oldControllerPoll = guard.token()
  assert.equal(guard.begin(), true)
  assert.equal(guard.begin(), false)
  assert.equal(guard.isRefreshing(), true)
  assert.equal(guard.isCurrent(oldPairingPoll), false)
  assert.equal(guard.isCurrent(guard.token()), false)
  guard.end()
  assert.equal(guard.isRefreshing(), false)
  assert.equal(guard.isCurrent(oldPairingPoll), false)
  assert.equal(guard.isCurrent(oldControllerPoll), false)
  assert.equal(guard.isCurrent(guard.token()), true)
  assert.equal(guard.begin(), true)
})

test('failed dismissals report storage errors and do not remove other messages', (t) => {
  t.mock.method(console, 'error', () => {})
  const storage = memoryStorage()
  let fail = false
  const store = createNoticeStore(() => ({
    getItem: storage.getItem,
    setItem: (key, value) => {
      if (fail) throw new Error('Storage unavailable')
      storage.setItem(key, value)
    }
  }))
  store.add('Active', 'Keep this')
  store.add('Dismissed', 'Remove this')
  fail = true
  store.dismiss(store.getSnapshot()[0].id)
  assert.deepEqual(store.getSnapshot().map(notice => notice.title), ['Active'])
  assert.match(store.getStorageError(), /could not be saved/)
  assert.match(store.getStorageError(), /dismissed messages may return/)
  fail = false
  store.add('New', 'Storage recovered')
  assert.equal(store.getStorageError(), null)
  assert.deepEqual(createNoticeStore(() => storage).getSnapshot().map(notice => notice.title), ['New', 'Active'])
})

test('new outcomes retain all undismissed messages and notify mounted panels', () => {
  const store = createNoticeStore(memoryStorage)
  let updates = 0
  const unsubscribe = store.subscribe(() => { updates++ })
  for (let i = 0; i < 25; i++) store.add('Installation', `Result ${i}`)
  assert.equal(store.getSnapshot().length, 25)
  assert.equal(store.getSnapshot()[0].body, 'Result 24')
  assert.equal(store.getSnapshot()[24].body, 'Result 0')
  assert.equal(new Set(store.getSnapshot().map(notice => notice.id)).size, 25)
  assert.equal(updates, 25)
  store.dismiss(-1)
  assert.equal(updates, 25)
  unsubscribe()
  store.add('Pairing', 'Press the pairing button')
  assert.equal(updates, 25)
})

test('unavailable or malformed storage is reported without breaking actions', (t) => {
  const logged = t.mock.method(console, 'error', () => {})
  for (const getStorage of [
    () => { throw new Error('Storage disabled') },
    () => ({ getItem: () => '{broken', setItem: () => {} }),
    () => ({ getItem: () => '{}', setItem: () => {} }),
    () => ({ getItem: () => '[null, {"id": 1}]', setItem: () => {} })
  ]) {
    const store = createNoticeStore(getStorage)
    assert.deepEqual(store.getSnapshot(), [])
    assert.match(store.getStorageError(), /could not be loaded/)
    assert.ok(logged.mock.calls.at(-1).arguments[1] instanceof Error)
    store.add('Installation failed', 'gpg remediation instructions')
    store.add('Installation failed', 'gpg remediation instructions')
    assert.equal(store.getSnapshot().length, 1)
  }
})

test('generic installer errors retain full detailed stdout separately', () => {
  const storage = memoryStorage()
  const store = createNoticeStore(() => storage)
  const output = `${'build output\n'.repeat(1000)}DKMS failure: missing kernel headers\nInstall matching headers, then retry.`
  store.add('Installation failed', 'Installer exited with status 1', output)
  const restored = createNoticeStore(() => storage).getSnapshot()[0]
  assert.equal(restored.body, 'Installer exited with status 1')
  assert.equal(restored.details, output)
})

test('full installer output remains in memory and save failures stay visible until storage recovers', (t) => {
  const logged = t.mock.method(console, 'error', () => {})
  const storage = memoryStorage()
  const quotaError = new Error('Diagnostic output exceeded storage quota')
  quotaError.name = 'QuotaExceededError'
  let storageFull = true
  const store = createNoticeStore(() => ({
    getItem: storage.getItem,
    setItem: (key, value) => {
      if (storageFull) throw quotaError
      storage.setItem(key, value)
    }
  }))
  const observedErrors = []
  store.subscribe(() => observedErrors.push(store.getStorageError()))
  assert.equal(store.getStorageError(), null)
  const output = 'Detailed DKMS failure\n'.repeat(10000)
  store.add('Installation failed', 'Installer exited with status 1', output)
  assert.equal(store.getSnapshot()[0].details, output)
  assert.match(observedErrors.at(-1), /could not be saved/)
  assert.match(store.getStorageError(), /storage may be full/)
  assert.equal(logged.mock.calls[0].arguments[1], quotaError)
  store.dismiss(store.getSnapshot()[0].id)
  assert.match(store.getStorageError(), /could not be saved/)
  assert.deepEqual(store.getSnapshot(), [])
  storageFull = false
  store.add('Pairing Mode Enabled', 'Press pairing button on controller')
  assert.equal(observedErrors.at(-1), null)
  assert.equal(store.getStorageError(), null)
  assert.deepEqual(createNoticeStore(() => storage).getSnapshot().map(notice => notice.title), ['Pairing Mode Enabled'])
})

test('migration failures are reported without resurrecting acknowledged notices', (t) => {
  t.mock.method(console, 'error', () => {})
  const storage = memoryStorage()
  storage.setItem('xone-decky.messages.v1', JSON.stringify([
    { id: 1, title: 'Old', body: 'Gone', dismissed: true },
    { id: 2, title: 'Active', body: 'Keep', dismissed: false }
  ]))
  let fail = true
  const getStorage = () => ({
    getItem: storage.getItem,
    setItem: (key, value) => {
      if (fail) throw new Error('Storage unavailable')
      storage.setItem(key, value)
    }
  })
  const store = createNoticeStore(getStorage)
  assert.deepEqual(store.getSnapshot().map(notice => notice.title), ['Active'])
  assert.match(store.getStorageError(), /could not be saved/)
  fail = false
  const restored = createNoticeStore(getStorage)
  assert.deepEqual(restored.getSnapshot().map(notice => notice.title), ['Active'])
  assert.equal(restored.getStorageError(), null)
  assert.doesNotMatch(storage.getItem(), /"Old"|dismissed/)
})

test('malformed legacy storage preserves valid active messages without overwriting the original data', (t) => {
  t.mock.method(console, 'error', () => {})
  const storage = memoryStorage()
  const saved = JSON.stringify([
    { id: 1, title: 'Old', body: 'Gone', dismissed: true },
    { id: 2, title: 'Active', body: 'Keep', details: 'Diagnostics', dismissed: false },
    { id: 3, title: 'Invalid' }
  ])
  storage.setItem('xone-decky.messages.v1', saved)
  const store = createNoticeStore(() => storage)
  assert.deepEqual(store.getSnapshot().map(notice => notice.title), ['Active'])
  assert.equal(store.getSnapshot()[0].details, 'Diagnostics')
  assert.match(store.getStorageError(), /could not be loaded/)
  assert.equal(storage.getItem(), saved)
})
