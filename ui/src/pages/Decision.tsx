// Reviewer decision page: the request, why it needs review, the agent's proposal, and the audit trail.
import { useState } from 'react'
import { Badge } from '@astryxdesign/core/Badge'
import { Banner } from '@astryxdesign/core/Banner'
import { Button } from '@astryxdesign/core/Button'
import { Card } from '@astryxdesign/core/Card'
import { Collapsible } from '@astryxdesign/core/Collapsible'
import { Divider } from '@astryxdesign/core/Divider'
import { useMediaQuery } from '@astryxdesign/core/hooks'
import { List, ListItem } from '@astryxdesign/core/List'
import { MetadataList, MetadataListItem } from '@astryxdesign/core/MetadataList'
import { NumberInput } from '@astryxdesign/core/NumberInput'
import { Selector } from '@astryxdesign/core/Selector'
import { HStack, Stack, StackItem, VStack } from '@astryxdesign/core/Stack'
import { Heading, Text } from '@astryxdesign/core/Text'
import { TextArea } from '@astryxdesign/core/TextArea'
import { api, type Action, type AuditEvent, type TicketDetail } from '../api'
import { ErrorBanner, ItemTile, Loading, PageHeader } from '../components/common'
import { REVIEWER_NAME, useApp } from '../context'
import { useLoad } from '../data'
import {
  ACTION_LABELS,
  ELIGIBILITY_LABELS,
  categoryLabel,
  REASON_LABELS,
  RESOLUTION_LABELS,
  RULES,
  day,
  money,
  moment,
  outcomeLabel,
  problemLabel,
} from '../format'
import { href } from '../router'

export function Decision({ ticketId }: { ticketId: string }) {
  const app = useApp()
  const ticket = useLoad(() => api.ticket(ticketId), `detail-${ticketId}-${app.version}`)
  const audit = useLoad(() => api.audit(ticketId), `audit-${ticketId}-${app.version}`)
  const isNarrow = useMediaQuery('(max-width: 900px)', true)

  if (ticket.error) {
    return (
      <VStack gap={6}>
        <PageHeader back={{ label: 'Queue', href: href({ name: 'queue' }) }} title={ticketId} />
        <ErrorBanner error={ticket.error} />
      </VStack>
    )
  }
  if (!ticket.data) return <Loading />
  const t = ticket.data
  const p = t.proposal
  const customerName = app.customers?.find((c) => c.customer_id === t.customer_id)?.name ?? t.customer_id
  const items = t.order?.items.filter((i) => (p?.item_ids.length ? p.item_ids : t.preferences?.item_ids ?? []).includes(i.item_id)) ?? []
  const title = p
    ? `${ACTION_LABELS[p.primary_action]}${p.proposed_amount ? ` ${money(p.proposed_amount)}` : ''}${items.length ? ` · ${items.map((i) => i.name).join(', ')}` : ''}`
    : t.ticket_id
  const isPending = t.pending?.type === 'approval_request'

  const main = (
    <VStack gap={4}>
      <RequestCard ticket={t} />
      {t.guardrail_outcome && t.guardrail_outcome !== 'auto_ok' && <RulesCard ticket={t} isPending={isPending} />}
      {p && <ProposalCard ticket={t} />}
      <AuditCard events={audit.data} error={audit.error} />
    </VStack>
  )
  const side = (
    <VStack gap={4}>
      {isPending ? <DecisionForm ticket={t} onDone={app.changed} /> : <OutcomeCard ticket={t} />}
      <CustomerCard ticket={t} name={customerName} />
      {t.order && <OrderCard ticket={t} />}
    </VStack>
  )

  return (
    <VStack gap={6}>
      <PageHeader
        back={{ label: isPending ? 'Queue' : 'All tickets', href: href(isPending ? { name: 'queue' } : { name: 'all' }) }}
        title={title}
        badge={
          isPending ? (
            <Badge variant="info" label="Needs review" />
          ) : t.waiting_for === 'customer' ? (
            <Badge variant="warning" label="Waiting on customer" />
          ) : t.status === 'resolved' ? (
            <Badge variant="success" label="Resolved" />
          ) : (
            <Badge variant="neutral" label={t.status.replace(/_/g, ' ')} />
          )
        }
        description={`${t.ticket_id} · ${customerName} · ${t.order_id ?? 'no order'}`}
      />
      {isNarrow ? (
        <VStack gap={4}>
          {side}
          {main}
        </VStack>
      ) : (
        <Stack direction="horizontal" gap={6} vAlign="start">
          <StackItem size="fill">{main}</StackItem>
          <Stack width={340} style={{ flexShrink: 0 }}>{side}</Stack>
        </Stack>
      )}
    </VStack>
  )
}

function RequestCard({ ticket: t }: { ticket: TicketDetail }) {
  const pref = t.preferences
  return (
    <Card padding={5}>
      <VStack gap={3}>
        <Heading level={2}>Customer's request</Heading>
        {t.message ? (
          <Text type="body">“{t.message}”</Text>
        ) : (
          <Text type="body" color="secondary">
            No message: sent from the help form only (routed without the intake model).
          </Text>
        )}
        {t.customer_replies.map((reply, i) => (
          <Text key={i} type="body">
            <Text type="body" color="secondary">
              Reply {i + 1}:{' '}
            </Text>
            “{reply}”
          </Text>
        ))}
        {pref && (
          <MetadataList>
            {pref.problem && <MetadataListItem label="Problem (form)">{problemLabel(pref.problem)}</MetadataListItem>}
            {pref.preferred_outcome && (
              <MetadataListItem label="Asked for (form)">{outcomeLabel(pref.preferred_outcome)}</MetadataListItem>
            )}
            {pref.item_ids.length > 0 && (
              <MetadataListItem label="Items (form)">
                {pref.item_ids.map((id) => t.order?.items.find((i) => i.item_id === id)?.name ?? id).join(', ')}
              </MetadataListItem>
            )}
          </MetadataList>
        )}
        {t.risk_signals.length > 0 && (
          <HStack gap={1} wrap="wrap" vAlign="center">
            <Text type="supporting" color="secondary">
              Intake flagged:
            </Text>
            {t.risk_signals.map((s) => (
              <Badge key={s} variant="error" label={s.replace(/_/g, ' ')} />
            ))}
          </HStack>
        )}
      </VStack>
    </Card>
  )
}

function RulesCard({ ticket: t, isPending }: { ticket: TicketDetail; isPending: boolean }) {
  const blocked = t.guardrail_outcome === 'blocked'
  return (
    <Card padding={5} variant={blocked ? 'red' : 'yellow'}>
      <VStack gap={3}>
        <Heading level={2}>{blocked ? 'Blocked by the guardrails' : isPending ? 'Why this needs review' : 'Why it went to review'}</Heading>
        <List density="compact">
          {t.triggered_rules.map((rule) => (
            <ListItem
              key={rule}
              label={RULES[rule]?.title ?? rule}
              description={<Text type="supporting">{RULES[rule]?.detail ?? ''}</Text>}
              endContent={<Badge variant="neutral" label={rule} />}
            />
          ))}
        </List>
      </VStack>
    </Card>
  )
}

function ProposalCard({ ticket: t }: { ticket: TicketDetail }) {
  const p = t.proposal!
  const names = new Map(t.order?.items.map((i) => [i.item_id, i.name]))
  return (
    <Card padding={5}>
      <VStack gap={3}>
        <HStack gap={2} vAlign="center">
          <StackItem size="fill">
            <Heading level={2}>Agent proposal</Heading>
          </StackItem>
          <Text type="supporting" color="secondary">
            Order & Policy agent · {t.llm_calls} model {t.llm_calls === 1 ? 'call' : 'calls'} in total
          </Text>
        </HStack>
        <MetadataList>
          <MetadataListItem label="Action">{ACTION_LABELS[p.primary_action]}</MetadataListItem>
          {p.proposed_amount && <MetadataListItem label="Amount">{money(p.proposed_amount)}</MetadataListItem>}
          <MetadataListItem label="If you reject">{ACTION_LABELS[p.fallback_action]}</MetadataListItem>
          <MetadataListItem label="Eligibility">{ELIGIBILITY_LABELS[p.eligibility] ?? p.eligibility}</MetadataListItem>
          <MetadataListItem label="Reason">{REASON_LABELS[p.reason_code] ?? p.reason_code}</MetadataListItem>
          {p.item_ids.length > 0 && (
            <MetadataListItem label="Items">{p.item_ids.map((id) => names.get(id) ?? id).join(', ')}</MetadataListItem>
          )}
          {p.policy_citations.length > 0 && (
            <MetadataListItem label="Policy cited">
              <HStack gap={1} wrap="wrap">
                {p.policy_citations.map((c) => (
                  <Badge key={c} variant="neutral" label={c} />
                ))}
              </HStack>
            </MetadataListItem>
          )}
        </MetadataList>
        <Divider />
        <VStack gap={1}>
          <Text type="label" color="secondary">
            Agent's reasoning (reviewers only)
          </Text>
          <Text type="body">{p.rationale}</Text>
        </VStack>
      </VStack>
    </Card>
  )
}

function DecisionForm({ ticket: t, onDone }: { ticket: TicketDetail; onDone: () => void }) {
  const pending = t.pending!
  const proposal = pending.proposal ?? t.proposal
  const isRefund = proposal?.primary_action === 'refund'
  const [amount, setAmount] = useState<number | null>(proposal?.proposed_amount ? Number(proposal.proposed_amount) : null)
  const [note, setNote] = useState('')
  const fallback = proposal?.fallback_action ?? 'explain_policy'
  const [override, setOverride] = useState<Action>(fallback === 'refund' ? 'explain_policy' : fallback)
  const [busy, setBusy] = useState<'approve' | 'reject'>()
  const [error, setError] = useState<string>()
  const max = pending.max_refund ? Number(pending.max_refund) : undefined
  const overrides: Action[] = ['replacement', 'store_credit', 'explain_policy', 'none']

  async function decide(decision: 'approve' | 'reject') {
    setBusy(decision)
    setError(undefined)
    try {
      await api.review(t.ticket_id, {
        decision,
        reviewer: REVIEWER_NAME,
        note,
        ...(decision === 'approve' && isRefund && amount !== null ? { approved_amount: amount.toFixed(2) } : {}),
        ...(decision === 'reject' ? { override_action: override } : {}),
      })
      onDone()
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(undefined)
    }
  }

  return (
    <Card padding={5} elevation="low">
      <VStack gap={4}>
        <Heading level={2}>Your decision</Heading>
        {pending.error && (
          <Banner status="error" title="Previous answer rejected" description={pending.error} collapsible={false} />
        )}
        {isRefund && (
          <NumberInput
            label="Refund amount"
            description={max !== undefined ? `Up to ${money(max)} can still be refunded for these items.` : undefined}
            value={amount}
            onChange={setAmount}
            min={0.01}
            max={max ?? null}
            step={0.01}
            units="USD"
            formatValue={(v) => v.toFixed(2)}
          />
        )}
        <TextArea label="Note" isOptional value={note} onChange={setNote} rows={2} placeholder="Visible in the audit trail" />
        {error && <ErrorBanner title="The decision was not saved" error={error} />}
        <Button
          label={
            isRefund && amount !== null
              ? `Approve refund of ${money(amount)}`
              : `Approve ${ACTION_LABELS[proposal?.primary_action ?? 'none'].toLowerCase()}`
          }
          variant="primary"
          size="lg"
          isLoading={busy === 'approve'}
          isDisabled={busy === 'reject' || (isRefund && (amount === null || amount <= 0))}
          onClick={() => decide('approve')}
          width="100%"
        />
        <Divider label="or" />
        <Selector
          label="If you reject, do this instead"
          value={override}
          onChange={(v) => v && setOverride(v as Action)}
          options={overrides.map((a) => ({
            value: a,
            label: ACTION_LABELS[a],
            description: a === fallback ? "The agent's fallback" : undefined,
          }))}
        />
        <Button
          label={`Reject: ${ACTION_LABELS[override].toLowerCase()}`}
          variant="secondary"
          isLoading={busy === 'reject'}
          isDisabled={busy === 'approve'}
          onClick={() => decide('reject')}
          width="100%"
        />
      </VStack>
    </Card>
  )
}

function OutcomeCard({ ticket: t }: { ticket: TicketDetail }) {
  if (t.waiting_for === 'customer') {
    return (
      <Banner
        status="warning"
        title="Waiting on the customer"
        description={`We asked which order this is about (${t.pending?.attempt ?? 1} of ${t.pending?.max_attempts ?? 2}).`}
        collapsible={false}
      />
    )
  }
  if (!t.resolution) {
    return <Banner status="info" title="In progress" description={t.status.replace(/_/g, ' ')} collapsible={false} />
  }
  return (
    <Card padding={5} variant="green">
      <VStack gap={3}>
        <Heading level={2}>{RESOLUTION_LABELS[t.resolution]}</Heading>
        <MetadataList>
          {t.refund && <MetadataListItem label="Amount">{money(t.refund.amount)}</MetadataListItem>}
          {t.refund && <MetadataListItem label="Refund ID">{t.refund.refund_id}</MetadataListItem>}
          {t.refund && (
            <MetadataListItem label="Approved by">
              {t.refund.approved_by === 'auto' ? 'Automatic (guardrails)' : t.refund.approved_by}
            </MetadataListItem>
          )}
          {t.offer_id && <MetadataListItem label="Offer">{t.offer_id}</MetadataListItem>}
          {t.final_reason_code && (
            <MetadataListItem label="Reason">{REASON_LABELS[t.final_reason_code] ?? t.final_reason_code}</MetadataListItem>
          )}
        </MetadataList>
      </VStack>
    </Card>
  )
}

function CustomerCard({ ticket: t, name }: { ticket: TicketDetail; name: string }) {
  const c = t.customer
  return (
    <Card padding={5}>
      <VStack gap={3}>
        <Heading level={3}>Customer</Heading>
        <MetadataList>
          <MetadataListItem label="Name">{name}</MetadataListItem>
          <MetadataListItem label="Account">
            {c?.high_risk ? <Badge variant="error" label="High risk" /> : <Badge variant="success" label="Not flagged" />}
          </MetadataListItem>
          {c && (
            <MetadataListItem label="Recent refunds">
              {c.recent_refunds} in {c.refund_lookback_days} days
            </MetadataListItem>
          )}
        </MetadataList>
      </VStack>
    </Card>
  )
}

function OrderCard({ ticket: t }: { ticket: TicketDetail }) {
  const o = t.order!
  return (
    <Card padding={5}>
      <VStack gap={3}>
        <Heading level={3}>Order {o.order_id}</Heading>
        <Text type="supporting" color="secondary">
          Ordered {day(o.ordered_at, true)} · {o.delivered_at ? `delivered ${day(o.delivered_at)}` : 'not delivered'} ·{' '}
          {money(o.total)}
          {Number(o.refunded_total) > 0 ? ` · ${money(o.refunded_total)} refunded` : ''}
        </Text>
        <List density="compact">
          {o.items.map((i) => (
            <ListItem
              key={i.item_id}
              startContent={<ItemTile category={i.category} />}
              label={i.name}
              description={`${categoryLabel(i.category)} · ${i.returnable ? (i.return_by ? `return by ${day(i.return_by)}${i.within_window ? '' : ' (closed)'}` : 'not delivered') : 'not returnable'}`}
              endContent={<Text type="body">{money(i.price)}</Text>}
            />
          ))}
        </List>
      </VStack>
    </Card>
  )
}

const NODE_LABELS: Record<string, string> = {
  router: 'Intake',
  order_check: 'Order check',
  ask_customer: 'Customer',
  order_policy: 'Order & Policy',
  guardrail: 'Guardrails',
  approval: 'Review',
  refund: 'Refund ledger',
  finalize: 'Decision',
}

interface LlmCall {
  model: string
  input_tokens: number
  output_tokens: number
  latency_ms: number
}

/** One readable line per audit event (internal details stay in the API's audit endpoint). */
function describe(e: AuditEvent): string {
  const p = e.payload as Record<string, any> // eslint-disable-line @typescript-eslint/no-explicit-any
  switch (e.node) {
    case 'router': {
      if (p.outcome === 'from_form') return 'Routed from the help form (no model call)'
      const r = p.router_result
      if (!r) return `Could not classify the ticket (${p.error ?? 'invalid output'})`
      const risks = r.risk_signals?.length ? `risk: ${r.risk_signals.join(', ')}` : 'no risk signals'
      return `${String(r.intent).replace(/_/g, ' ')}, order ${r.order_id ?? 'not given'}, ${risks}`
    }
    case 'order_check':
      if (p.result === 'ask_customer') return `Asked the customer for the order ID (${p.request?.reason ?? 'missing'})`
      if (p.escalation_reason) return `Escalated: ${p.escalation_reason}`
      return p.result === 'ok' ? `Order ${p.order_id} found on the customer's account` : `Order check: ${p.result}`
    case 'ask_customer':
      if (p.paused) return 'Waiting for the customer'
      return `Customer replied “${p.reply}”${p.order_id_found ? `, matched ${p.order_id_found} without a model call` : ''}`
    case 'order_policy': {
      const pr = p.proposal
      if (!pr) return `No valid proposal (${p.error ?? 'invalid output'})`
      return `Proposed ${String(pr.primary_action).replace(/_/g, ' ')}${pr.proposed_amount ? ` ${money(pr.proposed_amount)}` : ''} (${pr.reason_code})`
    }
    case 'guardrail': {
      const g = p.guardrail_decision
      return g ? `${String(g.outcome).replace(/_/g, ' ')} [${g.triggered_rules.join(', ')}]` : 'Checked'
    }
    case 'approval':
      if (p.paused) return 'Paused for review'
      return p.review ? `${p.review.decision === 'approve' ? 'Approved' : 'Rejected'} by ${p.review.reviewer}` : 'Reviewed'
    case 'refund':
      return p.refund_record ? `Refund ${p.refund_record.refund_id} of ${money(p.refund_record.amount)} recorded` : 'No refund'
    case 'finalize':
      return p.final_decision ? `Final: ${String(p.final_decision.resolution).replace(/_/g, ' ')}` : 'Finalized'
  }
  return ''
}

function AuditCard({ events, error }: { events?: AuditEvent[]; error?: string }) {
  const calls = (events ?? []).flatMap((e) => ((e.payload.llm_calls as LlmCall[] | undefined) ?? []))
  const seconds = calls.reduce((s, c) => s + c.latency_ms, 0) / 1000
  return (
    <Card padding={5}>
      <Collapsible
        defaultIsOpen={false}
        trigger={
          <HStack gap={2} vAlign="center">
            <Heading level={2}>Audit trail</Heading>
            <Text type="supporting" color="secondary">
              {events ? `${events.length} steps · ${calls.length} model calls · ${seconds.toFixed(1)} s` : ''}
            </Text>
          </HStack>
        }
      >
        {error && <ErrorBanner error={error} />}
        <List density="compact" hasDividers>
          {(events ?? []).map((e) => {
            const llm = (e.payload.llm_calls as LlmCall[] | undefined) ?? []
            return (
              <ListItem
                key={e.id}
                label={
                  <Text type="body">
                    <Text type="body" weight="semibold">
                      {NODE_LABELS[e.node] ?? e.node}:
                    </Text>{' '}
                    {describe(e)}
                  </Text>
                }
                description={
                  llm.length
                    ? llm.map((c) => `${c.model}, ${c.input_tokens} in / ${c.output_tokens} out tokens, ${c.latency_ms} ms`).join('; ')
                    : undefined
                }
                endContent={
                  <Text type="supporting" color="secondary">
                    {moment(e.at)}
                  </Text>
                }
              />
            )
          })}
        </List>
      </Collapsible>
    </Card>
  )
}
