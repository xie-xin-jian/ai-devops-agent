import type { StateCreator } from 'zustand'
import type { AppState } from '../useAppStore'
import type { MCPServer, StdioMCPConfig, SseMCPConfig } from '../../types'
import { mcpApi } from '../../api'

export interface McpSlice {
  mcpServers: MCPServer[]
  fetchMcpServers: () => Promise<void>
  connectMcp: (name: string) => Promise<void>
  disconnectMcp: (name: string) => Promise<void>
  connectStdioMcp: (config: StdioMCPConfig) => Promise<void>
  disconnectStdioMcp: (name: string) => Promise<void>
  connectSseMcp: (config: SseMCPConfig) => Promise<void>
  disconnectSseMcp: (name: string) => Promise<void>
}

export const createMcpSlice: StateCreator<AppState, [['zustand/immer', never]], [], McpSlice> = (set, get) => ({
  mcpServers: [],
  fetchMcpServers: async () => {
    try {
      const res = await mcpApi.list()
      set({ mcpServers: res.servers || [] })
    } catch (e: any) {
      set({ mcpServers: [] })
      get().showToast('error', e.message || '加载 MCP 失败')
    }
  },
  connectMcp: async (name) => {
    try {
      await mcpApi.connect(name)
      await get().fetchMcpServers()
      await get().fetchTools()
      get().showToast('success', `已连接 ${name}`)
    } catch (e: any) {
      get().showToast('error', e.message || '连接失败')
    }
  },
  disconnectMcp: async (name) => {
    try {
      await mcpApi.disconnect(name)
      await get().fetchMcpServers()
      await get().fetchTools()
      get().showToast('success', `已断开 ${name}`)
    } catch (e: any) {
      get().showToast('error', e.message || '断开失败')
    }
  },
  connectStdioMcp: async (config) => {
    try {
      await mcpApi.connectStdio(config)
      await get().fetchMcpServers()
      await get().fetchTools()
      get().showToast('success', `已连接标准 MCP 服务器 ${config.name}`)
    } catch (e: any) {
      get().showToast('error', e.message || '连接失败')
    }
  },
  disconnectStdioMcp: async (name) => {
    try {
      await mcpApi.disconnectStdio(name)
      await get().fetchMcpServers()
      await get().fetchTools()
      get().showToast('success', `已断开 ${name}`)
    } catch (e: any) {
      get().showToast('error', e.message || '断开失败')
    }
  },
  connectSseMcp: async (config) => {
    try {
      await mcpApi.connectSse(config)
      await get().fetchMcpServers()
      await get().fetchTools()
      get().showToast('success', `已连接远程 MCP 服务器 ${config.name}`)
    } catch (e: any) {
      get().showToast('error', e.message || '连接失败')
    }
  },
  disconnectSseMcp: async (name) => {
    try {
      await mcpApi.disconnectSse(name)
      await get().fetchMcpServers()
      await get().fetchTools()
      get().showToast('success', `已断开 ${name}`)
    } catch (e: any) {
      get().showToast('error', e.message || '断开失败')
    }
  },
})
