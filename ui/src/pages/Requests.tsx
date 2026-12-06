// The customer's requests, newest first, with where each one stands.
import { Badge } from '@astryxdesign/core/Badge'
import { Button } from '@astryxdesign/core/Button'
import { Card } from '@astryxdesign/core/Card'
import { EmptyState } from '@astryxdesign/core/EmptyState'
import { List, ListItem } from '@astryxdesign/core/List'
import { VStack } from '@astryxdesign/core/Stack'
import { Text } from '@astryxdesign/core/Text'
import { api, type TicketRow } from '../api'
import { ErrorBanner, Loading, PageHeader } from '../components/common'
import { useApp } from '../context'
import { useLoad } from '../data'
import { RESOLUTION_LABELS, customerStatus, formTitle, moment, ticketTitle } from '../format'
import { href } from '../router'

/** The customer's tickets, with a title for each form-only one (its list row has no text). */
async function loadRequests(customerId: string): Promise<TicketRow[]> {
  const [rows, orders] = await Promise.all([api.customerTickets(customerId), api.orders(customerId)])
  return Promise.all(
    rows.map(async (row) => {
      if (row.message.trim()) return row
      const t = await api.customerTicket(customerId, row.ticket_id)
      const items = orders.find((o) => o.order_id === t.order_id)?.items
      return { ...row, message: formTitle(t.preferences, items) }
    }),
  )
}

export function Requests() {
  const app = useApp()
  const tickets = useLoad(
    () => loadRequests(app.customerId),
    `tickets-${app.customerId}-${app.version}`,
  )
  return (
    <VStack gap={6}>
      <PageHeader
        title="Your requests"
        description="Everything you've asked us about, newest first."
        actions={<Button label="New request" variant="secondary" href={href({ name: 'orders' })} />}
      />
      {tickets.error && <ErrorBanner error={tickets.error} />}
      {tickets.isLoading && <Loading />}
      {tickets.data?.length === 0 && (
        <EmptyState
          title="No requests yet"
          description="Start from one of your orders when you need help."
          actions={<Button label="Go to your orders" variant="primary" href={href({ name: 'orders' })} />}
        />
      )}
      {!!tickets.data?.length && (
        <Card padding={2}>
          <List hasDividers density="spacious">
            {tickets.data.map((t) => {
              const status = customerStatus(t)
              const where = t.order_id ? `Order ${t.order_id}` : 'Order not chosen yet'
              return (
                <ListItem
                  key={t.ticket_id}
                  href={href({ name: 'request', ticketId: t.ticket_id })}
                  label={ticketTitle(t.message)}
                  description={`${t.ticket_id} · ${moment(t.created_at)} · ${where}`}
                  endContent={
                    <VStack gap={0.5} hAlign="end">
                      <Badge variant={status.variant} label={status.label} />
                      {t.resolution && (
                        <Text type="supporting" color="secondary">
                          {RESOLUTION_LABELS[t.resolution]}
                        </Text>
                      )}
                    </VStack>
                  }
                />
              )
            })}
          </List>
        </Card>
      )}
    </VStack>
  )
}
