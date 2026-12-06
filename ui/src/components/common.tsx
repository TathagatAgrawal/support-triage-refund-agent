// Building blocks shared by both portals: page header, loading and error states, item icons.
import type { ReactNode } from 'react'
import { Banner } from '@astryxdesign/core/Banner'
import { Card } from '@astryxdesign/core/Card'
import { Icon } from '@astryxdesign/core/Icon'
import { Link } from '@astryxdesign/core/Link'
import { HStack, StackItem, VStack } from '@astryxdesign/core/Stack'
import { Spinner } from '@astryxdesign/core/Spinner'
import { Heading, Text } from '@astryxdesign/core/Text'
import {
  ArrowLeft,
  Gift,
  Headphones,
  Home,
  Package,
  Shirt,
  Smartphone,
  type LucideIcon,
} from 'lucide-react'

export function PageHeader({
  title,
  description,
  back,
  badge,
  actions,
}: {
  title: ReactNode
  description?: ReactNode
  back?: { label: string; href: string }
  badge?: ReactNode
  actions?: ReactNode
}) {
  return (
    <VStack gap={1}>
      {back && (
        <Link href={back.href} color="secondary">
          <HStack gap={1} vAlign="center">
            <Icon icon={ArrowLeft} size="sm" color="inherit" />
            {back.label}
          </HStack>
        </Link>
      )}
      <HStack gap={4} vAlign="center" wrap="wrap">
        <StackItem size="fill">
          <HStack gap={2} vAlign="center" wrap="wrap">
            <Heading level={1}>{title}</Heading>
            {badge}
          </HStack>
        </StackItem>
        {actions}
      </HStack>
      {description && (
        <Text type="body" color="secondary">
          {description}
        </Text>
      )}
    </VStack>
  )
}

export function Loading({ label = 'Loading…' }: { label?: string }) {
  return (
    <HStack gap={2} vAlign="center" hAlign="center" paddingBlock={10}>
      <Spinner size="md" />
      <Text type="body" color="secondary">
        {label}
      </Text>
    </HStack>
  )
}

export function ErrorBanner({ error, title = 'Something went wrong' }: { error: string; title?: string }) {
  return <Banner status="error" title={title} description={error} collapsible={false} />
}

const CATEGORY_ICONS: Record<string, LucideIcon> = {
  electronics: Headphones,
  accessories: Smartphone,
  apparel: Shirt,
  home: Home,
  gift_cards: Gift,
}

/** A square tile with an icon for the item's category (the seed data has no product images). */
export function ItemTile({ category }: { category: string }) {
  return (
    <Card variant="muted" padding={2}>
      <Icon icon={CATEGORY_ICONS[category] ?? Package} size="md" color="secondary" />
    </Card>
  )
}
