// App-wide state: who the customer portal acts as, the service metadata, and a refresh counter.
import { createContext, useCallback, useContext, useState } from 'react'
import { api, type Customer, type Meta } from './api'
import { useLoad, useStored } from './data'

export const REVIEWER_NAME = 'Alex Reviewer'

export interface AppState {
  customers: Customer[] | undefined
  customer: Customer | undefined
  customerId: string
  setCustomerId: (id: string) => void
  meta: Meta | undefined
  error: string | undefined
  /** Bumped after any change (new ticket, reply, review) so lists and nav counts reload. */
  version: number
  changed: () => void
}

export function useHooks(): AppState {
  const [customerId, setCustomerId] = useStored('triage.customer', 'C-001')
  const [version, setVersion] = useState(0)
  const customers = useLoad(api.customers, 'customers')
  const meta = useLoad(api.meta, 'meta')
  const changed = useCallback(() => setVersion((v) => v + 1), [])
  return {
    customers: customers.data,
    customer: customers.data?.find((c) => c.customer_id === customerId),
    customerId,
    setCustomerId,
    meta: meta.data,
    error: customers.error ?? meta.error,
    version,
    changed,
  }
}

export const AppContext = createContext<AppState | null>(null)

export function useApp(): AppState {
  const app = useContext(AppContext)
  if (!app) throw new Error('useApp must be used inside AppContext')
  return app
}
