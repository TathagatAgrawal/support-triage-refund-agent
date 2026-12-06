// Every ticket, newest first, for reviewers: status, outcome, and a link to the full detail.
import { useState } from 'react'
import { Badge } from '@astryxdesign/core/Badge'
import { Button } from '@astryxdesign/core/Button'
import { Card } from '@astryxdesign/core/Card'
import { EmptyState } from '@astryxdesign/core/EmptyState'
import { Link } from '@astryxdesign/core/Link'
import { SegmentedControl, SegmentedControlItem } from '@astryxdesign/core/SegmentedControl'
import { VStack } from '@astryxdesign/core/Stack'
import { Table } from '@astryxdesign/core/Table'
import { Text } from '@astryxdesign/core/Text'
import { api, type TicketRow } from '../api'
import { ErrorBanner, Loading, PageHeader } from '../components/common'
import { useApp } from '../context'
import { useLoad } from '../data'
import { RESOLUTION_LABELS, formTitle, moment, ticketTitle } from '../format'
import { href } from '../router'

type Filter = 'all' | 'reviewer' | 'customer' | 'resolved'

function statusBadge(t: TicketRow) {
  if (t.waiting_for === 'reviewer') return <Badge variant="info" label="Needs review" />
  if (t.waiting_for === 'customer') return <Badge variant="warning" label="Waiting on customer" />
  if (t.status === 'resolved') return <Badge variant="success" label="Resolved" />
  return <Badge variant="neutral" label={t.status.replace(/_/g, ' ')} />
}

/** All tickets, plus a title for each form-only ticket (its list row has no text). */
async function loadTickets(): Promise<TicketRow[]> {
  const rows = await api.tickets()
  return Promise.all(
    rows.map(async (row) => {
      if (row.message.trim()) return row
      const d = await api.ticket(row.ticket_id)
      return { ...row, message: formTitle(d.preferences, d.order?.items) }
    }),
  )
}

export function AllTickets() {
  const app = useApp()
  const tickets = useLoad(loadTickets, `all-${app.version}`)
  const [filter, setFilter] = useState<Filter>('all')
  const names = new Map(app.customers?.map((c) => [c.customer_id, c.name]))
  const rows = (tickets.data ?? []).filter((t) =>
    filter === 'all' ? true : filter === 'resolved' ? t.status === 'resolved' : t.waiting_for === filter,
  )

  const columns = [
    {
      key: 'ticket',
      header: 'Ticket',
      renderCell: (t: TicketRow) => (
        <VStack gap={0}>
          <Link href={href({ name: 'decision', ticketId: t.ticket_id })} color="primary" weight="semibold">
            {ticketTitle(t.message, 'Help-form request')}
          </Link>
          <Text type="supporting" color="secondary">
            {t.ticket_id} · {moment(t.created_at)}
          </Text>
        </VStack>
      ),
    },
    { key: 'customer', header: 'Customer', renderCell: (t: TicketRow) => names.get(t.customer_id) ?? t.customer_id },
    { key: 'order', header: 'Order', renderCell: (t: TicketRow) => t.order_id ?? '—' },
    { key: 'status', header: 'Status', renderCell: statusBadge },
    {
      key: 'outcome',
      header: 'Outcome',
      renderCell: (t: TicketRow) => (t.resolution ? RESOLUTION_LABELS[t.resolution] : '—'),
    },
  ]

  return (
    <VStack gap={6}>
      <PageHeader
        title="All tickets"
        description="Every request, newest first. Open one to see the agent's proposal, the guardrails, and the audit trail."
        actions={<Button label="Refresh" variant="ghost" onClick={tickets.reload} />}
      />
      <SegmentedControl label="Filter tickets" value={filter} onChange={(v) => setFilter(v as Filter)}>
        <SegmentedControlItem value="all" label="All" />
        <SegmentedControlItem value="reviewer" label="Needs review" />
        <SegmentedControlItem value="customer" label="Waiting on customer" />
        <SegmentedControlItem value="resolved" label="Resolved" />
      </SegmentedControl>
      {tickets.error && <ErrorBanner error={tickets.error} />}
      {tickets.isLoading && <Loading />}
      {tickets.data && (
        <Card padding={0}>
          <Table
            data={rows}
            columns={columns}
            idKey="ticket_id"
            hasHover
            emptyState={<EmptyState title="No tickets" description="Nothing matches this filter." isCompact />}
          />
        </Card>
      )}
    </VStack>
  )
}
