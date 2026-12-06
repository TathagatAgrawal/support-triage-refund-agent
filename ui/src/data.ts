// Small data hooks: load once, reload on demand, and optionally poll while something is pending.
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'

export interface Loaded<T> {
  data: T | undefined
  error: string | undefined
  isLoading: boolean
  reload: () => void
}

/** Run `load` when `key` changes; poll every `pollMs` while `shouldPoll(data)` is true. */
export function useLoad<T>(
  load: () => Promise<T>,
  key: string,
  options: { pollMs?: number; shouldPoll?: (data: T) => boolean } = {},
): Loaded<T> {
  const [data, setData] = useState<T>()
  const [error, setError] = useState<string>()
  const [tick, setTick] = useState(0)
  const loadRef = useRef(load)
  useLayoutEffect(() => {
    loadRef.current = load
  })

  useEffect(() => {
    let cancelled = false
    loadRef.current().then(
      (value) => {
        if (cancelled) return
        setData(value)
        setError(undefined)
      },
      (err: Error) => {
        if (cancelled) return
        setError(err.message)
      },
    )
    return () => {
      cancelled = true
    }
  }, [key, tick])

  const { pollMs, shouldPoll } = options
  useEffect(() => {
    if (!pollMs || data === undefined || !shouldPoll?.(data)) return
    const timer = window.setTimeout(() => setTick((t) => t + 1), pollMs)
    return () => window.clearTimeout(timer)
  }, [data, pollMs, shouldPoll])

  const reload = useCallback(() => setTick((t) => t + 1), [])
  return { data, error, isLoading: data === undefined && error === undefined, reload }
}

/** A value kept in localStorage (falls back to memory when storage is unavailable). */
export function useStored(key: string, initial: string): [string, (value: string) => void] {
  const [value, setValue] = useState(() => {
    try {
      return window.localStorage.getItem(key) ?? initial
    } catch {
      return initial
    }
  })
  const update = useCallback(
    (next: string) => {
      setValue(next)
      try {
        window.localStorage.setItem(key, next)
      } catch {
        // storage unavailable: keep the in-memory value
      }
    },
    [key],
  )
  return [value, update]
}
