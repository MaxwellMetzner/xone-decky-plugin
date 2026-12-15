type RecoveryUpdate =
  | { kind: 'status', available?: boolean, error?: string, recovery_available?: boolean }
  | { kind: 'pairing', success: boolean, recovery_available?: boolean }
  | { kind: 'refresh', success: boolean }

export function updatePairingRecovery (current: boolean, update: RecoveryUpdate): boolean {
  if (update.kind === 'status') {
    if (update.recovery_available === true) return true
    if (update.available === false && update.recovery_available === false) return false
    return update.error == null ? false : current
  }
  if (update.success) return false
  if (update.kind === 'pairing' && update.recovery_available === true) return true
  return current
}
