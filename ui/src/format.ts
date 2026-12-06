// Formatting and human-readable labels shared by the customer portal and the reviewer console.
import type { Action, PreferredOutcome, ProblemType, Resolution, TicketRow } from './api'

const usd = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' })

export const money = (value: string | number | null | undefined): string =>
  value === null || value === undefined ? '' : usd.format(Number(value))

/** A calendar date ("2026-12-20") as "Dec 20" or "Dec 20, 2026". */
export function day(iso: string | null | undefined, withYear = false): string {
  if (!iso) return ''
  const [y, m, d] = iso.slice(0, 10).split('-').map(Number)
  return new Date(y, m - 1, d).toLocaleDateString('en-US', {
    month: 'short',
    day: 'numeric',
    ...(withYear ? { year: 'numeric' } : {}),
  })
}

/** A timestamp as "Dec 6, 10:42". */
export function moment(iso: string | null | undefined): string {
  if (!iso) return ''
  return new Date(iso).toLocaleString('en-US', {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  })
}

/** Time since a timestamp, e.g. "5 min", "2 h", "3 d". */
export function age(iso: string | null | undefined): string {
  if (!iso) return ''
  const minutes = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000))
  if (minutes < 1) return 'just now'
  if (minutes < 60) return `${minutes} min`
  if (minutes < 60 * 24) return `${Math.round(minutes / 60)} h`
  return `${Math.round(minutes / 1440)} d`
}

/** Whole days from one calendar date to another. */
export function daysBetween(fromIso: string, toIso: string): number {
  const ms = Date.parse(`${toIso.slice(0, 10)}T00:00:00Z`) - Date.parse(`${fromIso.slice(0, 10)}T00:00:00Z`)
  return Math.round(ms / 86400000)
}

export const PROBLEMS: { value: ProblemType; label: string; description: string }[] = [
  { value: 'damaged_or_defective', label: 'Damaged or not working', description: 'Arrived broken or stopped working' },
  { value: 'not_wanted', label: "Doesn't fit or not wanted", description: 'Wrong size, changed my mind' },
  { value: 'wrong_item', label: 'Wrong item received', description: 'Not what I ordered' },
  { value: 'other', label: 'Something else', description: 'Describe it below' },
]

export const OUTCOMES: { value: PreferredOutcome; label: string }[] = [
  { value: 'refund', label: 'Refund' },
  { value: 'replacement', label: 'Replacement' },
  { value: 'not_sure', label: 'Not sure' },
]

export const problemLabel = (value: ProblemType | null | undefined) =>
  PROBLEMS.find((p) => p.value === value)?.label ?? ''

export const outcomeLabel = (value: PreferredOutcome | null | undefined) =>
  OUTCOMES.find((o) => o.value === value)?.label ?? ''

export const ACTION_LABELS: Record<Action, string> = {
  refund: 'Refund',
  replacement: 'Replacement',
  store_credit: 'Store credit',
  explain_policy: 'Explain the policy',
  order_status_update: 'Order status update',
  none: 'No action',
}

export const RESOLUTION_LABELS: Record<Resolution, string> = {
  refund: 'Refunded',
  replacement: 'Replacement offered',
  store_credit: 'Store credit offered',
  explain_policy: 'Policy explained',
  order_status_update: 'Status shared',
  escalate: 'Passed to a specialist',
  no_action: 'Closed',
}

export const REASON_LABELS: Record<string, string> = {
  defective_in_window: 'Defective, within window',
  changed_mind_in_window: 'Changed mind, within window',
  customer_damage: 'Damaged after delivery (not covered)',
  outside_window: 'Outside the return window',
  non_returnable: 'Non-returnable item',
  not_delivered: 'Not delivered yet',
  order_status_inquiry: 'Order status question',
  policy_inquiry: 'Policy question',
  order_not_found: 'Order not found',
  insufficient_info: 'Not enough information',
  out_of_scope: 'Out of scope',
}

export const ELIGIBILITY_LABELS: Record<string, string> = {
  eligible: 'Eligible',
  ineligible: 'Not eligible',
  exception_needed: 'Exception needed',
  unknown: 'Unknown',
}

/** What each guardrail rule means, for reviewers (spec §8). */
export const RULES: Record<string, { title: string; detail: string }> = {
  'G-THRESHOLD': { title: 'Over auto-refund limit', detail: 'The amount is above the limit for automatic refunds.' },
  'G-PRIOR-REFUND': { title: 'Order already refunded', detail: 'This order has an earlier refund.' },
  'G-WINDOW': { title: 'Outside return window', detail: 'At least one item is past its return-by date, or eligibility is not clear.' },
  'G-NON-RETURNABLE': { title: 'Non-returnable item', detail: 'The policy says at least one item cannot be returned.' },
  'G-RISK-FLAG': { title: 'High-risk account', detail: "The customer's account is flagged." },
  'G-REPEAT': { title: 'Repeat refunds', detail: 'The customer had several refunds recently.' },
  'G-RISK-SIGNAL': { title: 'Risk in the message', detail: 'The message contains a possible prompt injection, a chargeback threat, or a legal threat.' },
  'G-UNKNOWN': { title: 'Eligibility unknown', detail: 'The agent could not tell whether the request is eligible.' },
  'G-REASON': { title: 'Reason not auto-refundable', detail: 'The refund reason is not one that may complete automatically (for example damage after delivery).' },
  'G-FORM-MISMATCH': { title: "Reason doesn't match the form", detail: 'The refund reason disagrees with the problem the customer picked, or they picked "Something else".' },
  'G-COMPENSATION': { title: 'Replacement or credit', detail: 'Costs money but has no amount to check automatically.' },
  'G-ORDER-MISMATCH': { title: 'Order mismatch', detail: 'The order does not belong to this customer.' },
  'G-ITEM-MISMATCH': { title: 'Item mismatch', detail: 'The proposal names items that are not on the order.' },
  'G-AMOUNT-CAP': { title: 'Amount over the cap', detail: 'The amount is above what can still be refunded for these items.' },
}

export const ruleTitle = (rule: string) => RULES[rule]?.title ?? rule

/** The customer-facing status of a ticket. */
export function customerStatus(row: Pick<TicketRow, 'status' | 'waiting_for' | 'resolution'>): {
  label: string
  variant: 'warning' | 'info' | 'success' | 'neutral'
} {
  if (row.waiting_for === 'customer') return { label: 'Needs your answer', variant: 'warning' }
  if (row.waiting_for === 'reviewer') return { label: 'In review', variant: 'info' }
  if (row.status === 'resolved') return { label: 'Resolved', variant: 'success' }
  return { label: 'In progress', variant: 'neutral' }
}

/** A short title for a ticket: its first sentence, or the form's problem. */
export function ticketTitle(message: string, fallback = 'Help request'): string {
  const text = message.trim()
  if (!text) return fallback
  const first = text.split(/(?<=[.!?])\s/)[0]
  return first.length > 90 ? `${first.slice(0, 87)}…` : first
}

/** A category slug ("gift_cards") as a label ("Gift cards"). */
export function categoryLabel(category: string): string {
  const text = category.replace(/_/g, ' ')
  return text.charAt(0).toUpperCase() + text.slice(1)
}

/** A title for a ticket sent without text: the form's problem and the items' names. */
export function formTitle(
  preferences: { problem: ProblemType | null; item_ids: string[] } | null | undefined,
  items: { item_id: string; name: string }[] | undefined,
): string {
  const problem = problemLabel(preferences?.problem) || 'Help request'
  const names = (items ?? []).filter((i) => preferences?.item_ids.includes(i.item_id)).map((i) => i.name)
  return names.length ? `${problem}: ${names.join(', ')}` : problem
}
