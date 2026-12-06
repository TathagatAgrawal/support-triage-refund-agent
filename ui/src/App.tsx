// App shell: top navigation with the Customer / Reviewer switch, and the page for the current route.
import { AppShell } from '@astryxdesign/core/AppShell'
import { Icon } from '@astryxdesign/core/Icon'
import { IconButton } from '@astryxdesign/core/IconButton'
import { Theme } from '@astryxdesign/core/theme'
import { Moon, Sun, SunMoon } from 'lucide-react'
import { themes, defaultThemeSlug } from './astryx-themes'
import { useStored } from './data'
import { Avatar } from '@astryxdesign/core/Avatar'
import { Badge } from '@astryxdesign/core/Badge'
import { Layout, LayoutContent } from '@astryxdesign/core/Layout'
import { SegmentedControl, SegmentedControlItem } from '@astryxdesign/core/SegmentedControl'
import { Selector } from '@astryxdesign/core/Selector'
import { HStack } from '@astryxdesign/core/Stack'
import { TopNav, TopNavHeading, TopNavItem } from '@astryxdesign/core/TopNav'
import { api } from './api'
import { ErrorBanner, Loading } from './components/common'
import { useLoad } from './data'
import { AppContext, REVIEWER_NAME, useHooks } from './context'
import { href, isReviewerRoute, navigate, useRoute } from './router'
import { GetHelp } from './pages/GetHelp'
import { Orders } from './pages/Orders'
import { RequestDetail } from './pages/RequestDetail'
import { Requests } from './pages/Requests'
import { AllTickets } from './pages/AllTickets'
import { Decision } from './pages/Decision'
import { Queue } from './pages/Queue'

type Mode = 'system' | 'light' | 'dark'
const NEXT_MODE: Record<Mode, Mode> = { system: 'light', light: 'dark', dark: 'system' }
const MODE_ICONS = { system: SunMoon, light: Sun, dark: Moon }

export default function App() {
  const [mode, setMode] = useStored('triage.mode', 'system')
  const current = (mode in NEXT_MODE ? mode : 'system') as Mode
  return (
    <Theme theme={themes[defaultThemeSlug]} mode={current}>
      <Portal mode={current} onModeChange={() => setMode(NEXT_MODE[current])} />
    </Theme>
  )
}

function Portal({ mode, onModeChange }: { mode: Mode; onModeChange: () => void }) {
  const route = useRoute()
  const app = useHooks()
  const reviewer = isReviewerRoute(route)
  const pending = useLoad(api.pendingReviews, `pending-${app.version}`)
  const tickets = useLoad(
    () => api.customerTickets(app.customerId),
    `tickets-${app.customerId}-${app.version}`,
  )
  const needsAnswer = tickets.data?.filter((t) => t.waiting_for === 'customer').length ?? 0
  const queueSize = pending.data?.length ?? 0

  const customerNav = (
    <HStack gap={1} vAlign="center">
      <TopNavItem label="Your orders" href={href({ name: 'orders' })} isSelected={route.name === 'orders' || route.name === 'help'} />
      <TopNavItem label="Your requests" href={href({ name: 'requests' })} isSelected={route.name === 'requests' || route.name === 'request'}>
        <HStack gap={1} vAlign="center">
          Your requests
          {needsAnswer > 0 && <Badge variant="warning" label={String(needsAnswer)} />}
        </HStack>
      </TopNavItem>
    </HStack>
  )
  const reviewerNav = (
    <HStack gap={1} vAlign="center">
      <TopNavItem label="Queue" href={href({ name: 'queue' })} isSelected={route.name === 'queue' || route.name === 'decision'}>
        <HStack gap={1} vAlign="center">
          Queue
          {queueSize > 0 && <Badge variant="info" label={String(queueSize)} />}
        </HStack>
      </TopNavItem>
      <TopNavItem label="All tickets" href={href({ name: 'all' })} isSelected={route.name === 'all'} />
    </HStack>
  )

  const identity = reviewer ? (
    <HStack gap={2} vAlign="center">
      <Avatar name={REVIEWER_NAME} size="sm" tooltip={false} />
    </HStack>
  ) : (
    <Selector
      label="Acting as customer"
      isLabelHidden
      variant="secondary"
      size="sm"
      value={app.customerId}
      onChange={(value) => {
        if (value) {
          app.setCustomerId(value)
          navigate({ name: 'orders' })
        }
      }}
      options={(app.customers ?? []).map((c) => ({
        value: c.customer_id,
        label: c.name,
        description: c.customer_id,
      }))}
    />
  )

  return (
    <AppContext.Provider value={app}>
      <AppShell
        height="auto"
        variant="wash"
        topNav={
          <TopNav
            heading={<TopNavHeading heading="Support Triage" headingHref={reviewer ? href({ name: 'queue' }) : href({ name: 'orders' })} />}
            startContent={reviewer ? reviewerNav : customerNav}
            endContent={
              <HStack gap={3} vAlign="center">
                <SegmentedControl
                  label="Portal"
                  size="sm"
                  value={reviewer ? 'reviewer' : 'customer'}
                  onChange={(value) => navigate(value === 'reviewer' ? { name: 'queue' } : { name: 'orders' })}
                >
                  <SegmentedControlItem value="customer" label="Customer" />
                  <SegmentedControlItem value="reviewer" label="Reviewer" />
                </SegmentedControl>
                {identity}
                <IconButton
                  label={`Color mode: ${mode} (click to change)`}
                  icon={<Icon icon={MODE_ICONS[mode]} size="sm" />}
                  variant="ghost"
                  size="sm"
                  onClick={onModeChange}
                />
              </HStack>
            }
          />
        }
      >
        <Layout
          height="auto"
          contentWidth={1040}
          content={
            <LayoutContent role="main" padding={6} isScrollable={false}>
              {app.error ? (
                <ErrorBanner title="Can't reach the support service" error={app.error} />
              ) : !app.customers ? (
                <Loading />
              ) : (
                <Page route={route} />
              )}
            </LayoutContent>
          }
        />
      </AppShell>
    </AppContext.Provider>
  )
}

function Page({ route }: { route: ReturnType<typeof useRoute> }) {
  switch (route.name) {
    case 'orders':
      return <Orders />
    case 'help':
      return <GetHelp orderId={route.orderId} itemId={route.itemId} />
    case 'requests':
      return <Requests />
    case 'request':
      return <RequestDetail ticketId={route.ticketId} />
    case 'queue':
      return <Queue />
    case 'all':
      return <AllTickets />
    case 'decision':
      return <Decision ticketId={route.ticketId} />
  }
}
