// A tiny hash router: routes are `#/path/segments`, so the app needs no server-side routing.
import { useEffect, useState } from 'react'

export type Route =
  | { name: 'orders' }
  | { name: 'help'; orderId: string; itemId?: string }
  | { name: 'requests' }
  | { name: 'request'; ticketId: string }
  | { name: 'queue' }
  | { name: 'all' }
  | { name: 'decision'; ticketId: string }

export function parseRoute(hash: string): Route {
  const [path, query = ''] = hash.replace(/^#\/?/, '').split('?')
  const parts = path.split('/').filter(Boolean).map(decodeURIComponent)
  const params = new URLSearchParams(query)
  switch (parts[0]) {
    case 'help':
      if (parts[1]) return { name: 'help', orderId: parts[1], itemId: params.get('item') ?? undefined }
      break
    case 'requests':
      return parts[1] ? { name: 'request', ticketId: parts[1] } : { name: 'requests' }
    case 'review':
      if (parts[1] === 'all') return { name: 'all' }
      return parts[1] ? { name: 'decision', ticketId: parts[1] } : { name: 'queue' }
  }
  return { name: 'orders' }
}

export function href(route: Route): string {
  switch (route.name) {
    case 'orders':
      return '#/orders'
    case 'help':
      return `#/help/${route.orderId}${route.itemId ? `?item=${route.itemId}` : ''}`
    case 'requests':
      return '#/requests'
    case 'request':
      return `#/requests/${route.ticketId}`
    case 'queue':
      return '#/review'
    case 'all':
      return '#/review/all'
    case 'decision':
      return `#/review/${route.ticketId}`
  }
}

export function navigate(route: Route): void {
  window.location.hash = href(route)
}

export function useRoute(): Route {
  const [route, setRoute] = useState(() => parseRoute(window.location.hash))
  useEffect(() => {
    const onChange = () => {
      setRoute(parseRoute(window.location.hash))
      window.scrollTo(0, 0)
    }
    window.addEventListener('hashchange', onChange)
    return () => window.removeEventListener('hashchange', onChange)
  }, [])
  return route
}

export function isReviewerRoute(route: Route): boolean {
  return route.name === 'queue' || route.name === 'all' || route.name === 'decision'
}
