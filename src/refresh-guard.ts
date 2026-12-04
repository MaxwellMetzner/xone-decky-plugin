export function createRefreshGuard (): {
  begin: () => boolean
  end: () => void
  isRefreshing: () => boolean
  token: () => number
  isCurrent: (token: number) => boolean
} {
  let refreshing = false
  let generation = 0
  return {
    begin () {
      if (refreshing) return false
      refreshing = true
      generation++
      return true
    },
    end () { refreshing = false },
    isRefreshing: () => refreshing,
    token: () => generation,
    isCurrent: (token) => !refreshing && token === generation
  }
}
