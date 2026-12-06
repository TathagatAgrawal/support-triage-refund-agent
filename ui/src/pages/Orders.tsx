// Customer portal home: every order with its items, return-by dates, and a way to get help.
import { Badge } from '@astryxdesign/core/Badge'
import { Banner } from '@astryxdesign/core/Banner'
import { Button } from '@astryxdesign/core/Button'
import { Card } from '@astryxdesign/core/Card'
import { Divider } from '@astryxdesign/core/Divider'
import { EmptyState } from '@astryxdesign/core/EmptyState'
import { List, ListItem } from '@astryxdesign/core/List'
import { HStack, StackItem, VStack } from '@astryxdesign/core/Stack'
import { Heading, Text } from '@astryxdesign/core/Text'
import { api, type Order, type OrderItem, type TicketRow } from '../api'
import { ErrorBanner, ItemTile, Loading, PageHeader } from '../components/common'
import { useApp } from '../context'
import { useLoad } from '../data'
import { categoryLabel, day, daysBetween, money, ticketTitle } from '../format'
import { href } from '../router'

export function Orders() {
  const app = useApp()
  const orders = useLoad(() => api.orders(app.customerId), `orders-${app.customerId}-${app.version}`)
  const tickets = useLoad(
    () => api.customerTickets(app.customerId),
    `tickets-${app.customerId}-${app.version}`,
  )
  const waiting = tickets.data?.filter((t) => t.waiting_for === 'customer') ?? []

  return (
    <VStack gap={6}>
      <PageHeader
        title="Your orders"
        description="Delivered items can be returned until the date shown. Need help? Start from the order."
      />
      {waiting.map((t) => (
        <Banner
          key={t.ticket_id}
          status="warning"
          title="One of your requests needs your answer"
          description={`“${ticketTitle(t.message)}”: we need to know which order it's about.`}
          collapsible={false}
          endContent={<Button label="Answer" variant="secondary" size="sm" href={href({ name: 'request', ticketId: t.ticket_id })} />}
        />
      ))}
      {orders.error && <ErrorBanner error={orders.error} />}
      {orders.isLoading && <Loading label="Loading your orders…" />}
      {orders.data?.length === 0 && (
        <EmptyState title="No orders yet" description="Orders you place will show up here." />
      )}
      {orders.data?.map((order) => (
        <OrderCard
          key={order.order_id}
          order={order}
          today={app.meta?.business_date}
          ticket={tickets.data?.find((t) => t.order_id === order.order_id)}
        />
      ))}
    </VStack>
  )
}

function OrderCard({ order, today, ticket }: { order: Order; today?: string; ticket?: TicketRow }) {
  const refunded = Number(order.refunded_total) > 0
  return (
    <Card padding={0}>
      <VStack gap={0}>
        <HStack gap={4} vAlign="center" wrap="wrap" padding={4}>
          <StackItem size="fill">
            <VStack gap={0.5}>
              <HStack gap={2} vAlign="center" wrap="wrap">
                <Heading level={2}>Order {order.order_id}</Heading>
                {order.delivered_at ? (
                  <Badge variant="success" label={`Delivered ${day(order.delivered_at)}`} />
                ) : (
                  <Badge variant="neutral" label={order.status === 'shipped' ? 'On its way' : 'Processing'} />
                )}
                {refunded && <Badge variant="blue" label={`Refunded ${money(order.refunded_total)}`} />}
              </HStack>
              <Text type="supporting" color="secondary">
                Ordered {day(order.ordered_at, true)} · {money(order.total)}
              </Text>
            </VStack>
          </StackItem>
          <HStack gap={2} vAlign="center">
            {ticket && (
              <Button
                label="View request"
                variant="ghost"
                href={href({ name: 'request', ticketId: ticket.ticket_id })}
              />
            )}
            <Button
              label={ticket ? 'Get help' : 'Get help with this order'}
              variant={ticket ? 'secondary' : 'primary'}
              href={href({ name: 'help', orderId: order.order_id })}
            />
          </HStack>
        </HStack>
        <Divider />
        <List density="spacious">
          {order.items.map((item) => (
            <ListItem
              key={item.item_id}
              startContent={<ItemTile category={item.category} />}
              label={item.name}
              description={`${categoryLabel(item.category)} · Item ${item.item_id}`}
              endContent={
                <VStack gap={0} hAlign="end">
                  <Text type="body" weight="semibold" hasTabularNumbers>
                    {money(item.price)}
                  </Text>
                  <ReturnStatus item={item} today={today} />
                </VStack>
              }
            />
          ))}
        </List>
      </VStack>
    </Card>
  )
}

function ReturnStatus({ item, today }: { item: OrderItem; today?: string }) {
  if (!item.returnable) {
    return (
      <Text type="supporting" color="secondary">
        Not returnable
      </Text>
    )
  }
  if (!item.return_by) {
    return (
      <Text type="supporting" color="secondary">
        Returnable after delivery
      </Text>
    )
  }
  if (!item.within_window) {
    return (
      <Text type="supporting" color="secondary">
        Return window closed {day(item.return_by)}
      </Text>
    )
  }
  const left = today ? daysBetween(today, item.return_by) : null
  return (
    <Text type="supporting" color="secondary">
      Return by {day(item.return_by)}
      {left !== null && ` · ${left === 0 ? 'last day' : `${left} days left`}`}
    </Text>
  )
}
