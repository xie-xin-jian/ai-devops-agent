import { useRef } from 'react'
import { QueryClient, useQuery, type QueryKey } from '@tanstack/react-query'

/**
 * 全站轮询统一走 TanStack Query：
 * 自动暂停不可见标签页（refetchIntervalInBackground=false）、聚焦时按需刷新、
 * 组件卸载自动取消，取代各页面手写 setInterval。
 */
export function usePolling<T = unknown>(
  key: QueryKey,
  fn: () => Promise<T>,
  intervalMs: number,
  options: { enabled?: boolean } = {},
) {
  const fnRef = useRef(fn)
  fnRef.current = fn
  const enabled = options.enabled ?? true
  return useQuery({
    queryKey: key,
    queryFn: () => fnRef.current(),
    enabled,
    refetchInterval: enabled ? intervalMs : false,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: true,
    staleTime: 0,
    retry: false,
  })
}

export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        retry: 1,
        refetchOnWindowFocus: true,
        staleTime: 5_000,
      },
    },
  })
}
