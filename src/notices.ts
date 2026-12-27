export interface Notice {
  id: number
  title: string
  body: string
  details?: string
}

interface StoredNotice extends Notice {
  dismissed?: boolean
}

interface NoticeStorage {
  getItem: (key: string) => string | null
  setItem: (key: string, value: string) => void
}

interface NoticeStore {
  getSnapshot: () => Notice[]
  getStorageError: () => string | null
  subscribe: (listener: () => void) => () => void
  add: (title: string, body: string, details?: string) => void
  dismiss: (id: number) => void
  dismissAll: () => void
}

const storageKey = 'xone-decky.messages.v1'

function isNotice (value: unknown): value is StoredNotice {
  if (typeof value !== 'object' || value === null) return false
  const notice = value as Partial<StoredNotice>
  return typeof notice.id === 'number' && Number.isFinite(notice.id) &&
    typeof notice.title === 'string' && typeof notice.body === 'string' &&
    (notice.dismissed === undefined || typeof notice.dismissed === 'boolean') &&
    (notice.details === undefined || typeof notice.details === 'string')
}

export function createNoticeStore (getStorage: () => NoticeStorage): NoticeStore {
  let notices: Notice[] = []
  let storageError: string | null = null
  let needsMigration = false
  try {
    const saved: unknown = JSON.parse(getStorage().getItem(storageKey) ?? '[]')
    if (!Array.isArray(saved)) throw new Error('Stored messages are not an array')
    const valid = saved.filter(isNotice)
    notices = valid.filter(notice => notice.dismissed !== true).map(({ id, title, body, details }) => ({ id, title, body, details }))
    if (!saved.every(isNotice)) throw new Error('Stored messages contain malformed messages')
    needsMigration = valid.some(notice => notice.dismissed !== undefined)
  } catch (error) {
    console.error('Unable to load Xone messages:', error)
    storageError = 'Messages could not be loaded: browser storage is unavailable or its data is malformed. Messages remain usable here, but may be incomplete or lost after a plugin reload or reboot.'
  }
  const listeners = new Set<() => void>()
  const save = (): void => {
    try {
      getStorage().setItem(storageKey, JSON.stringify(notices))
      storageError = null
    } catch (error) {
      console.error('Unable to save Xone messages:', error)
      storageError = 'Messages could not be saved: browser storage may be full or unavailable. Changes are only kept in memory; messages may be lost or dismissed messages may return after a plugin reload or reboot.'
    }
    listeners.forEach(listener => listener())
  }
  if (needsMigration) save()
  return {
    getSnapshot: (): Notice[] => notices,
    getStorageError: (): string | null => storageError,
    subscribe (listener: () => void): () => void {
      listeners.add(listener)
      return () => { listeners.delete(listener) }
    },
    add (title: string, body: string, details?: string): void {
      const previous = notices[0]
      if (previous !== undefined &&
        previous.title === title && previous.body === body && previous.details === details) return
      const id = notices.reduce((next, notice) => Math.max(next, notice.id + 1), Date.now())
      notices = [{ id, title, body, details }, ...notices]
      save()
    },
    dismiss (id: number): void {
      if (!notices.some(notice => notice.id === id)) return
      notices = notices.filter(notice => notice.id !== id)
      save()
    },
    dismissAll (): void {
      if (notices.length === 0) return
      notices = []
      save()
    }
  }
}
