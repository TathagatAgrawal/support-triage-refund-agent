// The help form: pick items, the problem, and the preferred outcome; text is optional.
import { useState } from 'react'
import { Banner } from '@astryxdesign/core/Banner'
import { Button } from '@astryxdesign/core/Button'
import { Card } from '@astryxdesign/core/Card'
import { CheckboxList, CheckboxListItem } from '@astryxdesign/core/CheckboxList'
import { useMediaQuery } from '@astryxdesign/core/hooks'
import { MetadataList, MetadataListItem } from '@astryxdesign/core/MetadataList'
import { RadioList, RadioListItem } from '@astryxdesign/core/RadioList'
import { SegmentedControl, SegmentedControlItem } from '@astryxdesign/core/SegmentedControl'
import { HStack, Stack, StackItem, VStack } from '@astryxdesign/core/Stack'
import { Heading, Text } from '@astryxdesign/core/Text'
import { TextArea } from '@astryxdesign/core/TextArea'
import { api, type Order, type PreferredOutcome, type ProblemType } from '../api'
import { ErrorBanner, ItemTile, Loading, PageHeader } from '../components/common'
import { useApp } from '../context'
import { useLoad } from '../data'
import { OUTCOMES, PROBLEMS, day, money } from '../format'
import { href, navigate } from '../router'

export function GetHelp({ orderId, itemId }: { orderId: string; itemId?: string }) {
  const app = useApp()
  const order = useLoad(() => api.order(app.customerId, orderId), `order-${app.customerId}-${orderId}`)
  return (
    <VStack gap={6}>
      <PageHeader
        back={{ label: 'Your orders', href: href({ name: 'orders' }) }}
        title={`Get help with order ${orderId}`}
        description="Tell us what's wrong. It takes less than a minute, and you won't need to type your order number."
      />
      {order.error && <ErrorBanner error={order.error} />}
      {order.isLoading && <Loading />}
      {order.data && <HelpForm order={order.data} initialItem={itemId} />}
    </VStack>
  )
}

function HelpForm({ order, initialItem }: { order: Order; initialItem?: string }) {
  const app = useApp()
  const isNarrow = useMediaQuery('(max-width: 900px)', true)
  const [itemIds, setItemIds] = useState<string[]>(
    initialItem ? [initialItem] : order.items.length === 1 ? [order.items[0].item_id] : [],
  )
  const [problem, setProblem] = useState<ProblemType | ''>('')
  const [outcome, setOutcome] = useState<PreferredOutcome>('not_sure')
  const [message, setMessage] = useState('')
  const [isSubmitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string>()
  const [tried, setTried] = useState(false)

  const needsText = problem === 'other' && !message.trim()
  const missing = itemIds.length === 0 || !problem || needsText

  async function submit() {
    setTried(true)
    if (missing) return
    setSubmitting(true)
    setError(undefined)
    try {
      const ticket = await api.createTicket({
        customer_id: app.customerId,
        order_id: order.order_id,
        item_ids: itemIds,
        problem: problem || undefined,
        preferred_outcome: outcome,
        message: message.trim(),
      })
      app.changed()
      navigate({ name: 'request', ticketId: ticket.ticket_id })
    } catch (err) {
      setError((err as Error).message)
      setSubmitting(false)
    }
  }

  const form = (
    <Card padding={6}>
      <VStack gap={6}>
        <CheckboxList
          label="Which item?"
          description={order.items.length > 1 ? 'Pick one or more.' : undefined}
          value={itemIds}
          onChange={setItemIds}
          hasDividers
          status={tried && itemIds.length === 0 ? { type: 'error', message: 'Pick at least one item.' } : undefined}
        >
          {order.items.map((item) => (
            <CheckboxListItem
              key={item.item_id}
              value={item.item_id}
              label={item.name}
              description={
                item.returnable
                  ? item.return_by
                    ? `Return by ${day(item.return_by)}${item.within_window ? '' : ' (window closed)'}`
                    : 'Not delivered yet'
                  : 'Not returnable'
              }
              endContent={
                <Text type="body" hasTabularNumbers>
                  {money(item.price)}
                </Text>
              }
            />
          ))}
        </CheckboxList>

        <RadioList
          label="What's the problem?"
          value={problem}
          onChange={(value) => setProblem(value as ProblemType)}
          status={tried && !problem ? { type: 'error', message: 'Pick the closest match.' } : undefined}
        >
          {PROBLEMS.map((p) => (
            <RadioListItem key={p.value} value={p.value} label={p.label} description={p.description} />
          ))}
        </RadioList>

        <TextArea
          label="Tell us more"
          isOptional={problem !== 'other'}
          isRequired={problem === 'other'}
          description={
            problem === 'other'
              ? 'Please describe the problem.'
              : 'Anything that helps us, like what happened and when.'
          }
          value={message}
          onChange={setMessage}
          rows={4}
          maxLength={4000}
          status={tried && needsText ? { type: 'error', message: 'Describe the problem.' } : undefined}
        />

        <VStack gap={2}>
          <Text type="label">What would you like?</Text>
          <SegmentedControl
            label="What would you like?"
            value={outcome}
            onChange={(value) => setOutcome(value as PreferredOutcome)}
          >
            {OUTCOMES.map((o) => (
              <SegmentedControlItem key={o.value} value={o.value} label={o.label} />
            ))}
          </SegmentedControl>
        </VStack>

        {error && <ErrorBanner title="We couldn't send your request" error={error} />}

        <VStack gap={2}>
          <HStack gap={2} vAlign="center">
            <Button
              label={isSubmitting ? 'Checking your request…' : 'Submit request'}
              variant="primary"
              size="lg"
              isLoading={isSubmitting}
              onClick={submit}
            />
            <Button label="Cancel" variant="ghost" size="lg" href={href({ name: 'orders' })} isDisabled={isSubmitting} />
          </HStack>
          <Text type="supporting" color="secondary">
            Small refunds for eligible items are approved right away. Others are checked by our team.
          </Text>
        </VStack>
      </VStack>
    </Card>
  )

  const summary = (
    <VStack gap={4}>
      <Card padding={4}>
        <VStack gap={3}>
          <Heading level={3}>Order summary</Heading>
          <HStack gap={3} vAlign="center">
            <ItemTile category={order.items[0]?.category ?? ''} />
            <VStack gap={0}>
              <Text type="body" weight="semibold">
                {order.items.map((i) => i.name).join(', ')}
              </Text>
              <Text type="supporting" color="secondary">
                {order.items.length} {order.items.length === 1 ? 'item' : 'items'}
              </Text>
            </VStack>
          </HStack>
          <MetadataList>
            <MetadataListItem label="Order">{order.order_id}</MetadataListItem>
            <MetadataListItem label="Ordered">{day(order.ordered_at, true)}</MetadataListItem>
            <MetadataListItem label="Delivered">
              {order.delivered_at ? day(order.delivered_at, true) : 'Not yet'}
            </MetadataListItem>
            <MetadataListItem label="Total">{money(order.total)}</MetadataListItem>
          </MetadataList>
        </VStack>
      </Card>
      <Banner
        status="info"
        title="What happens next"
        collapsible={false}
        description="We check your order against our return policy. Small refunds for eligible items are approved right away; anything else is reviewed by our team. You'll see every step in Your requests."
      />
    </VStack>
  )

  return isNarrow ? (
    <VStack gap={4}>
      {form}
      {summary}
    </VStack>
  ) : (
    <Stack direction="horizontal" gap={6} vAlign="start">
      <StackItem size="fill">{form}</StackItem>
      <Stack width={320} style={{ flexShrink: 0 }}>{summary}</Stack>
    </Stack>
  )
}
