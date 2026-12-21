import * as TabsPrimitive from '@radix-ui/react-tabs'
import type { ReactNode } from 'react'

export interface TabItem<K extends string> {
  key: K
  label: string
  icon?: ReactNode
  hint?: ReactNode
}

/**
 * Radix Tabs 封装：受控 API（value/onChange/items），补齐 tablist/tab 语义、
 * 方向键切换与 roving tabindex，替代手写 tab 按钮条。
 */
export function Tabs<K extends string>({
  value,
  onChange,
  items,
  extra,
  ariaLabel,
}: {
  value: K
  onChange: (value: K) => void
  items: TabItem<K>[]
  extra?: ReactNode
  ariaLabel?: string
}) {
  return (
    <TabsPrimitive.Root value={value} onValueChange={(next) => onChange(next as K)}>
      <TabsPrimitive.List
        aria-label={ariaLabel}
        className="mb-5 flex items-center gap-1 border-b border-border-primary"
      >
        {items.map((item) => (
          <TabsPrimitive.Trigger
            key={item.key}
            value={item.key}
            className="flex items-center gap-1.5 border-b-2 border-transparent px-3.5 py-2.5 text-[13px] text-text-secondary transition-colors hover:text-text-primary data-[state=active]:border-accent-primary data-[state=active]:font-medium data-[state=active]:text-text-primary"
          >
            {item.icon}
            {item.label}
            {item.hint !== undefined && (
              <span className="rounded-full bg-bg-tertiary px-1.5 py-0.5 text-[10px] text-text-tertiary">
                {item.hint}
              </span>
            )}
          </TabsPrimitive.Trigger>
        ))}
        {extra && <div className="ml-auto pb-2 text-[11px] text-text-tertiary">{extra}</div>}
      </TabsPrimitive.List>
    </TabsPrimitive.Root>
  )
}
