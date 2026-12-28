import { useSyncExternalStore } from 'react'

// Only mount one version of an action, including its menu and listeners.
const query = window.matchMedia('(max-width: 620px)')
const subscribe = update => {
  query.addEventListener('change', update)
  return () => query.removeEventListener('change', update)
}
export const useCompact = () => useSyncExternalStore(subscribe, () => query.matches)
