// One request as the customer sees it: the answer we need, the outcome, and the progress so far.
import { useState } from 'react'
import { Badge } from '@astryxdesign/core/Badge'
import { Banner } from '@astryxdesign/core/Banner'
import { Button } from '@astryxdesign/core/Button'
import { Card } from '@astryxdesign/core/Card'
import { useMediaQuery } from '@astryxdesign/core/hooks'
import { MetadataList, MetadataListItem } from '@astryxdesign/core/MetadataList'
import { RadioList, RadioListItem } from '@astryxdesign/core/RadioList'
import { HStack, Stack, StackItem, VStack } from '@astryxdesign/core/Stack'
import { Step, Stepper } from '@astryxdesign/core/Stepper'
import { Heading, Text } from '@astryxdesign/core/Text'
import { TextInput } from '@astryxdesign/core/TextInput'
import { api, type CustomerTicket, type Order } from '../api'
import { ErrorBanner, Loading, PageHeader } from '../components/common'
import { useApp } from '../context'
import { useLoad } from '../data'
import { customerStatus, day, formTitle, money, moment, outcomeLabel, problemLabel, ticketTitle } from '../format'
import { href } from '../router'

const OTHER = '__other__'

export function RequestDetail({ ticketId }: { ticketId: string }) {
  const app = useApp()
  const ticket = useLoad(
    () => api.customerTicket(app.customerId, ticketId),
    `ticket-${app.customerId}-${ticketId}-${app.version}`,
    { pollMs: 4000, shouldPoll: (t) => t.waiting_for === 'reviewer' },
  )
  const orders = useLoad(() => api.orders(app.customerId), `orders-${app.customerId}-${app.version}`)
  const isNarrow = useMediaQuery('(max-width: 900px)', true)

  if (ticket.error) {
    return (
      <VStack gap={6}>
        <PageHeader back={{ label: 'Your requests', href: href({ name: 'requests' }) }} title={ticketId} />
        <ErrorBanner error={ticket.error} />
      </VStack>
    )
  }
  if (!ticket.data) return <Loading />
  const t = ticket.data
  const order = orders.data?.find((o) => o.order_id === t.order_id)
  const status = customerStatus({ status: t.status, waiting_for: t.waiting_for, resolution: t.outcome?.resolution ?? null })

  const main = (
    <VStack gap={4}>
      {t.question && <OrderQuestion ticket={t} orders={orders.data ?? []} />}
      {t.waiting_for === 'reviewer' && (
        <Banner
          status="info"
          title="A member of our team is reviewing your request"
          description="Most reviews take a few minutes. This page updates by itself."
          collapsible={false}
        />
      )}
      {t.outcome && <OutcomeCard ticket={t} order={order} />}
      <YourRequest ticket={t} order={order} />
    </VStack>
  )
  const side = <Progress ticket={t} />

  return (
    <VStack gap={6}>
      <PageHeader
        back={{ label: 'Your requests', href: href({ name: 'requests' }) }}
        title={ticketTitle(t.message, formTitle(t.preferences, order?.items))}
        badge={<Badge variant={status.variant} label={status.label} />}
        description={`${t.ticket_id} · submitted ${moment(t.created_at)}`}
      />
      {isNarrow ? (
        <VStack gap={4}>
          {main}
          {side}
        </VStack>
      ) : (
        <Stack direction="horizontal" gap={6} vAlign="start">
          <StackItem size="fill">{main}</StackItem>
          <Stack width={320} style={{ flexShrink: 0 }}>{side}</Stack>
        </Stack>
      )}
    </VStack>
  )
}

function OrderQuestion({ ticket, orders }: { ticket: CustomerTicket; orders: Order[] }) {
  const app = useApp()
  const [picked, setChoice] = useState<string>()
  const choice = picked ?? orders[0]?.order_id ?? OTHER
  const [typed, setTyped] = useState('')
  const [isSending, setSending] = useState(false)
  const [error, setError] = useState<string>()
  const answer = choice === OTHER ? typed.trim() : choice
  const lead = ticket.question?.split(/\s*Please reply/)[0].trim() || 'Which order is this about?'

  async function send() {
    if (!answer) return
    setSending(true)
    setError(undefined)
    try {
      await api.reply(ticket.ticket_id, answer)
      app.changed()
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setSending(false)
    }
  }

  return (
    <Card padding={6} variant="yellow">
      <VStack gap={4}>
        <VStack gap={1}>
          <Heading level={2}>{lead}</Heading>
          <Text type="body" color="secondary">
            Pick the order below. We'll carry on as soon as you do.
          </Text>
        </VStack>
        <Card padding={2}>
          <RadioList label="Your orders" isLabelHidden value={choice} onChange={setChoice}>
            {orders.map((o) => (
              <RadioListItem
                key={o.order_id}
                value={o.order_id}
                label={o.items.map((i) => i.name).join(', ')}
                description={`${o.order_id} · ${o.delivered_at ? `Delivered ${day(o.delivered_at)}` : 'Not delivered yet'} · ${money(o.total)}`}
              />
            ))}
            <RadioListItem value={OTHER} label="It's not listed" description="Enter an order ID instead" />
          </RadioList>
        </Card>
        {choice === OTHER && (
          <TextInput label="Order ID" placeholder="ORD-1234" value={typed} onChange={setTyped} onEnter={send} />
        )}
        {error && <ErrorBanner title="We couldn't send your answer" error={error} />}
        <HStack gap={3} vAlign="center" wrap="wrap">
          <Button
            label={answer ? `Continue with ${answer}` : 'Continue'}
            variant="primary"
            isLoading={isSending}
            isDisabled={!answer}
            onClick={send}
          />
        </HStack>
      </VStack>
    </Card>
  )
}

function OutcomeCard({ ticket, order }: { ticket: CustomerTicket; order?: Order }) {
  const outcome = ticket.outcome!
  const items = order?.items.filter((i) => ticket.preferences?.item_ids.includes(i.item_id)) ?? []
  const headline = {
    refund: `Refund of ${money(outcome.refund_amount)} issued`,
    replacement: 'A replacement is on its way',
    store_credit: 'Store credit issued',
    explain_policy: "This request isn't covered by our return policy",
    order_status_update: 'Here is where your order stands',
    escalate: 'We passed your request to a support specialist',
    no_action: 'No action was needed',
  }[outcome.resolution]
  const detail = {
    refund: 'The money goes back to your original payment method within 3–5 business days.',
    replacement: "We'll ship a replacement for the item at no cost.",
    store_credit: 'The credit is available on your account now.',
    explain_policy: 'We checked your order against our return policy. Our team can explain the details.',
    order_status_update: order?.delivered_at
      ? `Order ${order.order_id} was delivered on ${day(order.delivered_at, true)}.`
      : `Order ${ticket.order_id ?? ''} hasn't been delivered yet.`,
    escalate: "They'll get back to you by email.",
    no_action: '',
  }[outcome.resolution]
  const good = ['refund', 'replacement', 'store_credit', 'order_status_update'].includes(outcome.resolution)
  return (
    <Card padding={6} variant={good ? 'green' : 'default'}>
      <VStack gap={3}>
        <Heading level={2}>{headline}</Heading>
        {detail && <Text type="body">{detail}</Text>}
        {(outcome.refund_amount || items.length > 0) && (
          <MetadataList>
            {outcome.refund_amount && <MetadataListItem label="Amount">{money(outcome.refund_amount)}</MetadataListItem>}
            {items.length > 0 && <MetadataListItem label="Items">{items.map((i) => i.name).join(', ')}</MetadataListItem>}
          </MetadataList>
        )}
      </VStack>
    </Card>
  )
}

function YourRequest({ ticket, order }: { ticket: CustomerTicket; order?: Order }) {
  const p = ticket.preferences
  const items = order?.items.filter((i) => p?.item_ids.includes(i.item_id)) ?? []
  return (
    <Card padding={6}>
      <VStack gap={3}>
        <Heading level={3}>Your request</Heading>
        {ticket.message ? (
          <Text type="body">“{ticket.message}”</Text>
        ) : (
          <Text type="body" color="secondary">
            Sent from the help form, without a message.
          </Text>
        )}
        <MetadataList>
          <MetadataListItem label="Order">{ticket.order_id ?? 'Not chosen yet'}</MetadataListItem>
          {items.length > 0 && <MetadataListItem label="Items">{items.map((i) => i.name).join(', ')}</MetadataListItem>}
          {p?.problem && <MetadataListItem label="Problem">{problemLabel(p.problem)}</MetadataListItem>}
          {p?.preferred_outcome && (
            <MetadataListItem label="You asked for">{outcomeLabel(p.preferred_outcome)}</MetadataListItem>
          )}
        </MetadataList>
        <HStack gap={2} wrap="wrap">
          <Button label="Back to your requests" variant="secondary" href={href({ name: 'requests' })} />
          {ticket.order_id && (
            <Button label="Something else? Get help" variant="ghost" href={href({ name: 'help', orderId: ticket.order_id })} />
          )}
        </HStack>
      </VStack>
    </Card>
  )
}

function Progress({ ticket }: { ticket: CustomerTicket }) {
  const short: Record<string, string> = {
    received: 'We received your request',
    order_id_requested: 'We asked which order',
    customer_replied: 'You replied',
    in_review: 'In review with our team',
    resolved: 'Resolved',
  }
  const done = ticket.timeline.map((entry) => ({
    label: entry.kind === 'refunded' && ticket.outcome?.refund_amount
      ? `Refund of ${money(ticket.outcome.refund_amount)} issued`
      : short[entry.kind] ?? entry.text,
    at: moment(entry.at),
  }))
  const next: string[] = []
  if (ticket.waiting_for === 'customer') next.push('Check against our return policy')
  if (ticket.status !== 'resolved') next.push('Resolved')
  const steps = [...done.map((d) => ({ ...d, upcoming: false })), ...next.map((label) => ({ label, at: '', upcoming: true }))]
  const active = Math.max(0, done.length - 1)
  return (
    <Card padding={4}>
      <VStack gap={3}>
        <Heading level={3}>Progress</Heading>
        <Stepper activeStep={ticket.status === 'resolved' ? steps.length : active} orientation="vertical" density="compact" label="Request progress">
          {steps.map((s, i) => (
            <Step
              key={i}
              step={i}
              label={s.label}
              description={
                s.upcoming
                  ? undefined
                  : i === active && ticket.waiting_for === 'customer'
                    ? `${s.at} · waiting for you`
                    : s.at
              }
              status={i === active && ticket.waiting_for === 'customer' ? 'warning' : undefined}
              isDisabled={s.upcoming}
            />
          ))}
        </Stepper>
      </VStack>
    </Card>
  )
}
