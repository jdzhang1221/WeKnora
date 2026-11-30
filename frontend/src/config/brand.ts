/** Customer presentation settings. Protocol names and provider IDs stay upstream-compatible. */
export const BRAND = Object.freeze({
  name: 'Shunio',
  displayName: 'Shunio 数牛',
  slug: 'shunio',
  logo: '/brand/shunio-logo.png',
  icon: '/brand/shunio-icon.png',
  sidebar: Object.freeze({
    name: '华勤财务',
    subtitle: '智慧审计平台',
    displayName: '华勤财务智慧审计平台',
    icon: '/brand/hqcw-icon.svg',
  }),
  docsBaseUrl: '/help/',
  sandboxImage: 'shunio/sandbox:hqcw1127-v1.0.0',
  widgetScript: 'shunio-widget.js',
})

/** Translate product prose without changing cloud providers, headers or internal keys. */
export function brandText(value: string): string {
  return value
    .replace(/(?<![A-Za-z0-9_-])WeKnora(?!\s*Cloud|[A-Za-z0-9_])/g, BRAND.name)
    .replace(/\bweknora-(app|ui|docreader)\b/g, `${BRAND.slug}-$1`)
}

/** Keep upstream locale bundles intact so future merges only need this presentation layer. */
export function brandLocaleMessages<T>(messages: T): T {
  if (typeof messages === 'string') return brandText(messages) as T
  if (Array.isArray(messages)) return messages.map(brandLocaleMessages) as T
  if (messages && typeof messages === 'object') {
    return Object.fromEntries(
      Object.entries(messages).map(([key, value]) => [key, brandLocaleMessages(value)]),
    ) as T
  }
  return messages
}
