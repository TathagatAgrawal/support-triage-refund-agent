// Typed client for the triage HTTP API (spec §13.2). Amounts arrive as decimal strings.

export type Money = string
export type TicketStatus =
  | 'received'
  | 'routed'
  | 'assessed'
  | 'guardrail_checked'
  | 'awaiting_customer'
  | 'awaiting_approval'
  | 'refunding'
  | 'finalizing'
  | 'resolved'
export type WaitingFor = 'customer' | 'reviewer'
export type Action =
  | 'refund'
  | 'replacement'
  | 'store_credit'
  | 'explain_policy'
  | 'order_status_update'
  | 'none'
export type Resolution =
  | 'refund'
  | 'replacement'
  | 'store_credit'
  | 'explain_policy'
  | 'order_status_update'
  | 'escalate'
  | 'no_action'
export type ProblemType = 'damaged_or_defective' | 'not_wanted' | 'wrong_item' | 'other'
export type PreferredOutcome = 'refund' | 'replacement' | 'not_sure'

export interface Meta {
  business_date: string
  auto_refund_limit: Money
  max_order_id_requests: number
  override_actions: Action[]
  llm_available: boolean
}

export interface Customer {
  customer_id: string
  name: string
  member_since: string
}

export interface OrderItem {
  item_id: string
  sku: string
  name: string
  category: string
  price: Money
  returnable: boolean
  return_window_days: number | null
  return_by: string | null
  within_window: boolean
}

export interface Order {
  order_id: string
  status: string
  ordered_at: string
  delivered_at: string | null
  total: Money
  refunded_total: Money
  items: OrderItem[]
}

export interface Preferences {
  item_ids: string[]
  problem: ProblemType | null
  preferred_outcome: PreferredOutcome | null
}

export interface TimelineEntry {
  at: string
  kind: 'received' | 'order_id_requested' | 'customer_replied' | 'in_review' | 'refunded' | 'resolved'
  text: string
}

export interface CustomerTicket {
  ticket_id: string
  order_id: string | null
  message: string
  status: TicketStatus
  waiting_for: WaitingFor | null
  preferences: Preferences | null
  question: string | null
  outcome: { resolution: Resolution; refund_amount: Money | null; offer: string | null } | null
  timeline: TimelineEntry[]
  created_at: string | null
}

export type TicketRow = {
  ticket_id: string
  customer_id: string
  order_id: string | null
  status: TicketStatus
  waiting_for: WaitingFor | null
  resolution: Resolution | null
  message: string
  created_at: string | null
}

export interface Proposal {
  eligibility: string
  primary_action: Action
  proposed_amount: Money | null
  item_ids: string[]
  fallback_action: Action
  reason_code: string
  policy_citations: string[]
  rationale: string
}

export interface Pending {
  type: 'order_id_request' | 'approval_request'
  reason: 'missing' | 'not_found' | 'not_owned' | null
  attempt: number | null
  max_attempts: number | null
  order_id_given: string | null
  proposal: Proposal | null
  triggered_rules: string[]
  max_refund: Money | null
  error: string | null
}

export type TicketDetail = {
  ticket_id: string
  customer_id: string
  message: string
  customer_replies: string[]
  preferences: Preferences | null
  status: TicketStatus
  waiting_for: WaitingFor | null
  intent: string | null
  risk_signals: string[]
  order_id: string | null
  order: Order | null
  customer: {
    customer_id: string
    name: string
    high_risk: boolean
    recent_refunds: number
    refund_lookback_days: number
  } | null
  proposal: Proposal | null
  guardrail_outcome: 'auto_ok' | 'needs_approval' | 'blocked' | null
  triggered_rules: string[]
  pending: Pending | null
  refund: { refund_id: string; amount: Money; approved_by: string } | null
  resolution: Resolution | null
  final_reason_code: string | null
  offer_id: string | null
  llm_calls: number
}

export interface AuditEvent {
  id: number
  node: string
  at: string
  payload: Record<string, unknown>
}

export interface NewTicket {
  customer_id: string
  message?: string
  order_id?: string
  item_ids?: string[]
  problem?: ProblemType
  preferred_outcome?: PreferredOutcome
}

export interface ReviewBody {
  decision: 'approve' | 'reject'
  reviewer: string
  approved_amount?: string
  override_action?: Action
  note?: string
}

/** An error response from the API, with its HTTP status and readable detail. */
export class ApiError extends Error {
  status: number

  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

function detailText(detail: unknown): string {
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return detail
      .map((d) => (typeof d === 'object' && d && 'msg' in d ? String(d.msg) : String(d)))
      .join('; ')
  }
  return 'Something went wrong'
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response
  try {
    response = await fetch(`/api${path}`, {
      ...init,
      headers: { 'Content-Type': 'application/json', ...init?.headers },
    })
  } catch {
    throw new ApiError(0, 'The service is unreachable. Is `triage serve` running?')
  }
  if (!response.ok) {
    let detail: unknown = response.statusText
    try {
      detail = (await response.json()).detail
    } catch {
      // keep the status text
    }
    throw new ApiError(response.status, detailText(detail))
  }
  return response.json() as Promise<T>
}

const post = <T>(path: string, body: unknown) =>
  request<T>(path, { method: 'POST', body: JSON.stringify(body) })

export const api = {
  meta: () => request<Meta>('/meta'),
  customers: () => request<Customer[]>('/customers'),
  orders: (customerId: string) => request<Order[]>(`/customers/${customerId}/orders`),
  order: (customerId: string, orderId: string) =>
    request<Order>(`/customers/${customerId}/orders/${orderId}`),
  customerTickets: (customerId: string) =>
    request<TicketRow[]>(`/customers/${customerId}/tickets`),
  customerTicket: (customerId: string, ticketId: string) =>
    request<CustomerTicket>(`/customers/${customerId}/tickets/${ticketId}`),
  createTicket: (body: NewTicket) => post<CustomerTicket>('/tickets', body),
  reply: (ticketId: string, reply: string) =>
    post<CustomerTicket>(`/tickets/${ticketId}/reply`, { reply }),
  pendingReviews: () => request<TicketRow[]>('/reviews/pending'),
  tickets: () => request<TicketRow[]>('/tickets'),
  ticket: (ticketId: string) => request<TicketDetail>(`/tickets/${ticketId}`),
  audit: (ticketId: string) => request<AuditEvent[]>(`/tickets/${ticketId}/audit`),
  review: (ticketId: string, body: ReviewBody) => post<TicketDetail>(`/reviews/${ticketId}`, body),
}
