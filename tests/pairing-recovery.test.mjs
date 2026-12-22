import { strict as assert } from 'node:assert'
import { test } from 'node:test'
import { updatePairingRecovery } from '../src/pairing-recovery.ts'

test('pairing or status errors can offer recovery even when the adapter is available', () => {
  let recovery = updatePairingRecovery(false, { kind: 'pairing', success: false, recovery_available: true })
  assert.equal(recovery, true)
  recovery = updatePairingRecovery(recovery, { kind: 'status', error: 'EPROTO', recovery_available: true })
  assert.equal(recovery, true)
  recovery = updatePairingRecovery(recovery, { kind: 'status', error: 'Status unavailable' })
  assert.equal(recovery, true)
  recovery = updatePairingRecovery(recovery, { kind: 'refresh', success: false })
  assert.equal(recovery, true)
  recovery = updatePairingRecovery(recovery, { kind: 'refresh', success: true })
  assert.equal(recovery, false)
})

test('successful status and pairing updates clear recovery while reported errors retain it', () => {
  assert.equal(updatePairingRecovery(false, { kind: 'status', recovery_available: true }), true)
  assert.equal(updatePairingRecovery(true, { kind: 'status', error: 'EPROTO', recovery_available: false }), true)
  assert.equal(updatePairingRecovery(true, { kind: 'status', available: false, error: 'Initializing', recovery_available: false }), false)
  assert.equal(updatePairingRecovery(true, { kind: 'status' }), false)
  assert.equal(updatePairingRecovery(true, { kind: 'status', recovery_available: false }), false)
  assert.equal(updatePairingRecovery(true, { kind: 'pairing', success: true }), false)
  assert.equal(updatePairingRecovery(false, { kind: 'pairing', success: false }), false)
})
