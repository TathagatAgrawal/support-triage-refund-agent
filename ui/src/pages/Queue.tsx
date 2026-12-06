// Reviewer queue: tickets the guardrails sent to a person, with why each one needs review.
import { Badge } from '@astryxdesign/core/Badge'
import { Button } from '@astryxdesign/core/Button'
import { Card } from '@astryxdesign/core/Card'
import { EmptyState } from '@astryxdesign/core/EmptyState'
import { Grid } from '@astryxdesign/core/Grid'
import { Link } from '@astryxdesign/core/Link'
import { MetadataList, MetadataListItem } from '@astryxdesign/core/MetadataList'
import { HStack, VStack } from '@astryxdesign/core/Stack'
import { Table, pixel } from '@astryxdesign/core/Table'
import { Heading, Text } from '@astryxdesign/core/Text'
import { api, type TicketDetail, type TicketRow } from '../api'
import { ErrorBanner, Loading, PageHeader } from '../components/common'
import { useApp } from '../context'
import { useLoad } from '../data'
import { ACTION_LABELS, RULES, age, formTitle, money, ruleTitle, ticketTitle } from '../format'
import { href } from '../router'

type QueueRow = {
  row: TicketRow
  detail: TicketDetail
}

async function loadQueue(): Promise<{ rows: QueueRow[]; all: TicketRow[] }> {
  const [pending, all] = await Promise.all([api.pendingReviews(), api.tickets()])
  const details = await Promise.all(pending.map((row) => api.ticket(row.ticket_id)))
  return { rows: pending.map((row, i) => ({ row, detail: details[i] })), all }
}

export function Queue() {
  const app = useApp()
  const queue = useLoad(loadQueue, `queue-${app.version}`, { pollMs: 10000, shouldPoll: () => true })
  const names = new Map(app.customers?.map((c) => [c.customer_id, c.name]))
  const all = queue.data?.all ?? []
  const counts = {
    review: queue.data?.rows.length ?? 0,
    customer: all.filter((t) => t.waiting_for === 'customer').length,
    resolved: all.filter((t) => t.status === 'resolved').length,
  }
  const rulesSeen = [...new Set(queue.data?.rows.flatMap((r) => r.detail.triggered_rules) ?? [])]

  const columns = [
    {
      key: 'ticket',
      header: 'Ticket',
      renderCell: ({ row, detail }: QueueRow) => (
        <VStack gap={0}>
          <Link href={href({ name: 'decision', ticketId: row.ticket_id })} color="primary" weight="semibold">
            {ticketTitle(row.message, formTitle(detail.preferences, detail.order?.items))}
          </Link>
          <Text type="supporting" color="secondary">
            {row.ticket_id} · {detail.order_id ?? 'no order'}
          </Text>
        </VStack>
      ),
    },
    {
      key: 'customer',
      header: 'Customer',
      renderCell: ({ row }: QueueRow) => <Text type="body">{names.get(row.customer_id) ?? row.customer_id}</Text>,
    },
    {
      key: 'proposed',
      header: 'Proposed',
      renderCell: ({ detail }: QueueRow) => (
        <VStack gap={0}>
          <Text type="body">{detail.proposal ? ACTION_LABELS[detail.proposal.primary_action] : 'n/a'}</Text>
          <Text type="supporting" color="secondary" hasTabularNumbers>
            {detail.proposal?.proposed_amount ? money(detail.proposal.proposed_amount) : ''}
          </Text>
        </VStack>
      ),
    },
    {
      key: 'why',
      header: 'Why it needs review',
      renderCell: ({ detail }: QueueRow) => (
        <HStack gap={1} wrap="wrap">
          {detail.triggered_rules.map((rule) => (
            <Badge key={rule} variant={rule === 'G-RISK-SIGNAL' || rule === 'G-RISK-FLAG' ? 'error' : 'warning'} label={ruleTitle(rule)} />
          ))}
        </HStack>
      ),
    },
    {
      key: 'waiting',
      header: 'Waiting',
      width: pixel(90),
      renderCell: ({ row }: QueueRow) => (
        <Text type="supporting" color="secondary">
          {age(row.created_at)}
        </Text>
      ),
    },
    {
      key: 'open',
      header: '',
      width: pixel(110),
      align: 'end' as const,
      renderCell: ({ row }: QueueRow) => (
        <Button label="Review" size="sm" variant="primary" href={href({ name: 'decision', ticketId: row.ticket_id })} />
      ),
    },
  ]

  return (
    <VStack gap={6}>
      <PageHeader
        title="Review queue"
        description={`Refunds and compensation the guardrails sent to a person. Eligible refunds up to ${money(app.meta?.auto_refund_limit)} for low-risk customers never land here.`}
        actions={<Button label="Refresh" variant="ghost" onClick={queue.reload} />}
      />
      <Grid columns={3} gap={4}>
        <Stat label="Needs review" value={counts.review} />
        <Stat label="Waiting on customer" value={counts.customer} />
        <Stat label="Resolved" value={counts.resolved} />
      </Grid>
      {queue.error && <ErrorBanner error={queue.error} />}
      {queue.isLoading && <Loading label="Loading the queue…" />}
      {queue.data && (
        <Card padding={0}>
          <Table
            data={queue.data.rows}
            columns={columns}
            idKey={(r) => r.row.ticket_id}
            hasHover
            verticalAlign="middle"
            emptyState={
              <EmptyState
                title="Nothing to review"
                description="New tickets that need a person will show up here."
                isCompact
              />
            }
          />
        </Card>
      )}
      {rulesSeen.length > 0 && (
        <Card padding={4}>
          <VStack gap={3}>
            <Heading level={3}>What the reasons mean</Heading>
            <MetadataList>
              {rulesSeen.map((rule) => (
                <MetadataListItem key={rule} label={ruleTitle(rule)}>
                  {RULES[rule]?.detail ?? ''} ({rule})
                </MetadataListItem>
              ))}
            </MetadataList>
          </VStack>
        </Card>
      )}
    </VStack>
  )
}

function Stat({ label, value }: { label: string; value: number }) {
  return (
    <Card padding={4}>
      <VStack gap={1}>
        <Text type="supporting" color="secondary">
          {label}
        </Text>
        <Text type="display-3" hasTabularNumbers>
          {value}
        </Text>
      </VStack>
    </Card>
  )
}
