import { useEffect, useState } from 'react'

// Breakpoint shared with styles.css — keep the two in sync.
export const NARROW = '(max-width: 899px)'    // library is a menu, the source sits under its answer

export function matches(query) {
  return typeof matchMedia === 'function' && matchMedia(query).matches
}

export function useMedia(query) {
  const [on, setOn] = useState(() => matches(query))
  useEffect(() => {
    if (typeof matchMedia !== 'function') return undefined
    const mq = matchMedia(query)
    const onChange = () => setOn(mq.matches)
    onChange()
    mq.addEventListener?.('change', onChange)
    return () => mq.removeEventListener?.('change', onChange)
  }, [query])
  return on
}
