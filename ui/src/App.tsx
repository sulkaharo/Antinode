import { useCallback, useEffect, useState } from 'react'
import {
  Activity,
  BookOpen,
  ChevronDown,
  Compass,
  Play,
  RefreshCw,
  Server,
  Settings,
  Sliders,
} from 'lucide-react'
import { api } from './api'
import type { AppState } from './types'
import { PlaybackView } from './views/PlaybackView'
import { SetupView } from './views/SetupView'
import { CalibrateView } from './views/CalibrateView'
import { AlgorithmView } from './views/AlgorithmView'
import { RoomView } from './views/RoomView'

type Section = 'playback' | 'calibrate' | 'room' | 'setup' | 'algorithm'

export function App() {
  const [state, setState] = useState<AppState | null>(null)
  const [section, setSection] = useState<Section>('playback')
  const [hostMenuOpen, setHostMenuOpen] = useState(false)
  const [customHost, setCustomHost] = useState('')
  const [switching, setSwitching] = useState(false)
  const [scanning, setScanning] = useState(false)
  const [discovered, setDiscovered] = useState<Array<{ host: string; label: string }>>([])
  const [didAutoGuide, setDidAutoGuide] = useState(false)

  const scanLan = async () => {
    setScanning(true)
    try {
      const res = await api.discoverHosts()
      const items = (res.agents || [])
        .map((a) => {
          const h = a.address || a.ip || a.host || ''
          const lbl = a.name ? `${a.name} (${h})` : h
          return h ? { host: h, label: lbl } : null
        })
        .filter((x): x is { host: string; label: string } => Boolean(x))
      setDiscovered(items)
    } catch {
      setDiscovered([])
    } finally {
      setScanning(false)
    }
  }

  const refresh = useCallback(async (refreshSync = false) => {
    const data = await api.getState(refreshSync)
    setState(data)
    setCustomHost((prev) => prev || data.host)
  }, [])

  useEffect(() => {
    refresh(true).catch(() => {})
    const id = window.setInterval(() => {
      refresh(false).catch(() => {})
    }, 3500)
    return () => window.clearInterval(id)
  }, [refresh])

  useEffect(() => {
    if (state && !didAutoGuide) {
      setDidAutoGuide(true)
      if (state.connected && !state.configured) {
        setSection('setup')
      }
    }
  }, [state, didAutoGuide])

  const switchHost = async (host: string) => {
    setSwitching(true)
    setHostMenuOpen(false)
    try {
      const next = await api.setHost(host)
      setState(next)
      if (next.connected && !next.configured) {
        setSection('setup')
      }
    } finally {
      setSwitching(false)
    }
  }

  return (
    <div className="min-h-screen bg-[#0C0D0F] text-[#ECEAE4] flex flex-col">
      {/* Studio faceplate header */}
      <header className="sticky top-0 z-40 h-14 border-b border-[#1E2025] bg-[#111316]/95 backdrop-blur px-6 flex items-center justify-between gap-4 shadow-[0_1px_0_rgba(255,255,255,0.03)]">
        {/* Left: Brand mark + Mode selector */}
        <div className="flex items-center gap-7">
          <button
            onClick={() => setSection('playback')}
            className="flex items-center gap-2.5 cursor-pointer group"
          >
            <div className="w-7 h-7 rounded-md bg-[#181A1F] border border-[#2C2F37] flex items-center justify-center text-[#D4A359] shadow-[inset_0_1px_0_rgba(255,255,255,0.06)]">
              <Activity className="w-3.5 h-3.5" />
            </div>
            <div className="text-left">
              <div className="text-[13px] font-semibold tracking-[0.18em] text-[#ECEAE4] leading-none">
                ANTINODE
              </div>
              <div className="text-[9px] tracking-[0.22em] uppercase text-[#666A73] mt-1">
                Acoustic Engine
              </div>
            </div>
          </button>

          <nav className="flex items-center rounded-md bg-[#090A0C] border border-[#1E2025] p-0.5">
            <button
              onClick={() => setSection('playback')}
              className={`inline-flex items-center gap-1.5 px-3.5 py-1 rounded text-[11px] font-medium tracking-wide uppercase transition cursor-pointer ${
                section === 'playback'
                  ? 'bg-[#1D2026] text-[#E6BC78] shadow-[inset_0_1px_0_rgba(255,255,255,0.06)] border border-[#2E323B]'
                  : 'text-[#7C8089] hover:text-[#ECEAE4] border border-transparent'
              }`}
            >
              <Play className="w-3 h-3" />
              Playback
            </button>
            <button
              onClick={() => setSection('calibrate')}
              className={`inline-flex items-center gap-1.5 px-3.5 py-1 rounded text-[11px] font-medium tracking-wide uppercase transition cursor-pointer ${
                section === 'calibrate'
                  ? 'bg-[#1D2026] text-[#E6BC78] shadow-[inset_0_1px_0_rgba(255,255,255,0.06)] border border-[#2E323B]'
                  : 'text-[#7C8089] hover:text-[#ECEAE4] border border-transparent'
              }`}
            >
              <Sliders className="w-3 h-3" />
              Calibrate
            </button>
            <button
              onClick={() => setSection('room')}
              className={`inline-flex items-center gap-1.5 px-3.5 py-1 rounded text-[11px] font-medium tracking-wide uppercase transition cursor-pointer ${
                section === 'room'
                  ? 'bg-[#1D2026] text-[#E6BC78] shadow-[inset_0_1px_0_rgba(255,255,255,0.06)] border border-[#2E323B]'
                  : 'text-[#7C8089] hover:text-[#ECEAE4] border border-transparent'
              }`}
            >
              <Compass className="w-3 h-3" />
              Room
            </button>
            <button
              onClick={() => setSection('algorithm')}
              className={`inline-flex items-center gap-1.5 px-3.5 py-1 rounded text-[11px] font-medium tracking-wide uppercase transition cursor-pointer ${
                section === 'algorithm'
                  ? 'bg-[#1D2026] text-[#E6BC78] shadow-[inset_0_1px_0_rgba(255,255,255,0.06)] border border-[#2E323B]'
                  : 'text-[#7C8089] hover:text-[#ECEAE4] border border-transparent'
              }`}
            >
              <BookOpen className="w-3 h-3" />
              Algorithm
            </button>
          </nav>
        </div>

        {/* Right: Host Switcher + Dedicated System Setup */}
        <div className="flex items-center gap-2.5">
          <div className="relative">
            <button
              onClick={() => setHostMenuOpen((v) => !v)}
              className="inline-flex items-center gap-2 px-3 py-1.5 rounded-md border border-[#24272D] bg-[#16181C] hover:border-[#343841] text-xs transition cursor-pointer shadow-[inset_0_1px_0_rgba(255,255,255,0.04)]"
            >
              <span
                className={`w-1.5 h-1.5 rounded-full ${
                  !state
                    ? 'bg-[#4B5563]'
                    : state.connected
                    ? 'bg-[#4ADE80] shadow-[0_0_6px_rgba(74,222,128,0.65)]'
                    : 'bg-[#E06C65]'
                }`}
              />
              <span className="font-medium text-[#ECEAE4] text-[11px] tracking-wide">
                {switching ? 'Switching...' : state?.host_label || 'Connecting...'}
              </span>
              {state?.connected && (
                <span className="font-mono-tech text-[10px] text-[#7C8089] hidden sm:inline uppercase">
                  / {state.transport.running ? state.transport.profile || state.transport.mode : 'Idle'}
                </span>
              )}
              <ChevronDown className="w-3 h-3 text-[#7C8089]" />
            </button>

            {hostMenuOpen && (
              <div className="absolute right-0 mt-2 w-72 rounded-lg studio-panel p-3 space-y-2 z-50 shadow-2xl">
                <div className="flex items-center justify-between px-1">
                  <span className="text-[10px] font-semibold uppercase tracking-[0.16em] text-[#7C8089]">
                    Target Audio Engine
                  </span>
                  <button
                    onClick={scanLan}
                    disabled={scanning}
                    className="font-mono-tech text-[10px] text-[#D4A359] hover:text-[#E6BC78] cursor-pointer"
                  >
                    {scanning ? 'SCANNING...' : 'SCAN LAN'}
                  </button>
                </div>
                <button
                  onClick={() => switchHost('')}
                  className={`w-full rounded-md px-3 py-2 text-left text-xs flex items-center justify-between border transition cursor-pointer ${
                    state && !state.is_remote
                      ? 'border-[#D4A359]/60 bg-[#D4A359]/10 text-[#E6BC78]'
                      : 'border-[#22252A] bg-[#0F1114] hover:border-[#32363E] text-[#ECEAE4]'
                  }`}
                >
                  <span className="inline-flex items-center gap-2">
                    <Server className="w-3.5 h-3.5 text-[#4ADE80]" />{' '}
                    {state && !state.is_remote && state.host_label !== 'This computer'
                      ? `This appliance (${state.host_label})`
                      : 'This computer (Local)'}
                  </span>
                </button>
                {(!state || state.is_remote || state.host_label === 'This computer') && (
                  <button
                    onClick={() => switchHost('antinode.local')}
                    className={`w-full rounded-md px-3 py-2 text-left text-xs flex items-center justify-between border transition cursor-pointer ${
                      state?.is_remote && state?.host === 'antinode.local'
                        ? 'border-[#D4A359]/60 bg-[#D4A359]/10 text-[#E6BC78]'
                        : 'border-[#22252A] bg-[#0F1114] hover:border-[#32363E] text-[#ECEAE4]'
                    }`}
                  >
                    <span className="inline-flex items-center gap-2">
                      <Server className="w-3.5 h-3.5 text-[#D4A359]" /> Antinode Pi (antinode.local)
                    </span>
                  </button>
                )}
                {discovered
                  .filter(
                    (d) =>
                      d.host !== 'antinode.local' &&
                      (!state || !d.label.toLowerCase().includes(state.host_label.toLowerCase()))
                  )
                  .map((d) => (
                    <button
                      key={d.host}
                      onClick={() => switchHost(d.host)}
                      className={`w-full rounded-md px-3 py-2 text-left text-xs flex items-center justify-between border transition cursor-pointer ${
                        state?.host === d.host
                          ? 'border-[#D4A359]/60 bg-[#D4A359]/10 text-[#E6BC78]'
                          : 'border-[#22252A] bg-[#0F1114] hover:border-[#32363E] text-[#ECEAE4]'
                      }`}
                    >
                      <span className="inline-flex items-center gap-2">
                        <Server className="w-3.5 h-3.5 text-[#4ADE80]" /> {d.label}
                      </span>
                    </button>
                  ))}

                <div className="pt-1.5 border-t border-[#22252A] flex gap-1.5">
                  <input
                    placeholder="host or IP (e.g. antinode.local)"
                    value={customHost}
                    onChange={(e) => setCustomHost(e.target.value)}
                    className="flex-1 rounded-md border border-[#24272D] bg-[#090A0C] px-2.5 py-1.5 text-xs text-[#ECEAE4] placeholder:text-[#4F535C]"
                  />
                  <button
                    onClick={() => switchHost(customHost)}
                    className="px-3 py-1.5 rounded-md bg-[#D4A359] hover:bg-[#E6BC78] text-[#0C0D0F] text-xs font-semibold cursor-pointer"
                  >
                    Connect
                  </button>
                </div>
              </div>
            )}
          </div>

          <button
            onClick={() => setSection('setup')}
            title="System Setup & Channel Routing"
            className={`relative inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-[11px] font-medium uppercase tracking-wide border transition cursor-pointer ${
              section === 'setup'
                ? 'border-[#D4A359]/60 bg-[#D4A359]/12 text-[#E6BC78]'
                : 'border-[#24272D] bg-[#16181C] hover:border-[#343841] text-[#8C8F96] hover:text-[#ECEAE4]'
            }`}
          >
            <Settings className="w-3.5 h-3.5" />
            <span className="hidden md:inline">System Setup</span>
            {state && state.connected && !state.configured && (
              <span className="absolute -top-1 -right-1 w-2 h-2 rounded-full bg-[#E5A93C] ring-2 ring-[#111316]" />
            )}
          </button>
        </div>
      </header>

      <main className="flex-1">
        {section === 'algorithm' ? (
          <AlgorithmView />
        ) : section === 'room' ? (
          <RoomView state={state} />
        ) : !state ? (
          <div className="max-w-md mx-auto py-24 text-center text-xs tracking-wide uppercase text-[#7C8089] flex flex-col items-center gap-3">
            <RefreshCw className="w-4 h-4 animate-spin text-[#D4A359]" />
            Connecting to engine...
          </div>
        ) : !state.connected && section !== 'setup' ? (
          <div className="max-w-lg mx-auto py-20 px-6">
            <div className="rounded-lg studio-panel p-6 space-y-3 border-[#E06C65]/30">
              <div className="text-sm font-semibold uppercase tracking-wider text-[#E06C65]">
                Unreachable: {state.host_label}
              </div>
              <p className="text-xs text-[#8C8F96] font-mono-tech">
                {state.error || 'Connection refused or timed out.'}
              </p>
              <div className="flex gap-2 pt-2">
                <button
                  onClick={() => refresh(true)}
                  className="px-3.5 py-2 rounded-md bg-[#D4A359] hover:bg-[#E6BC78] text-[#0C0D0F] text-xs font-semibold cursor-pointer"
                >
                  Retry
                </button>
                <button
                  onClick={() => switchHost('')}
                  className="px-3.5 py-2 rounded-md border border-[#2A2D34] bg-[#16181C] hover:border-[#3A3E48] text-xs text-[#ECEAE4] cursor-pointer"
                >
                  Switch to This Computer
                </button>
              </div>
            </div>
          </div>
        ) : section === 'playback' ? (
          <PlaybackView state={state} onRefresh={refresh} onNavigate={setSection} />
        ) : section === 'setup' ? (
          <SetupView hostLabel={state.host_label} onSaved={() => refresh(true)} />
        ) : (
          <CalibrateView state={state} onRefresh={refresh} />
        )}
      </main>
    </div>
  )
}
