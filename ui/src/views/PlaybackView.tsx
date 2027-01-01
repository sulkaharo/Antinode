import { useEffect, useRef, useState } from 'react'
import {
  Activity,
  ArrowRight,
  Play,
  Radio,
  Settings,
  Sliders,
  Square,
  Upload,
  Volume2,
  VolumeX,
} from 'lucide-react'
import { api } from '../api'
import { LiveSpectrum } from '../components/LiveSpectrum'
import type { AppState, LiveTelemetry } from '../types'

interface Props {
  state: AppState
  onRefresh: (refreshSync?: boolean) => Promise<void>
  onNavigate: (section: 'playback' | 'calibrate' | 'setup') => void
}

function dbToPct(db: number): number {
  return Math.max(0, Math.min(100, ((db + 60) / 60) * 100))
}

export function PlaybackView({ state, onRefresh, onNavigate }: Props) {
  const tp = state.transport
  const [vol, setVol] = useState(tp.volume_db)
  const [dragging, setDragging] = useState(false)
  const [muted, setMuted] = useState(false)
  const [preMuteVol, setPreMuteVol] = useState(tp.volume_db)
  const [showMonitors, setShowMonitors] = useState(true)
  const [live, setLive] = useState<LiveTelemetry | null>(null)
  const spectrumRef = useRef<{ f: number[]; db: number[] } | null>(null)
  const [busyMsg, setBusyMsg] = useState('')
  const [errMsg, setErrMsg] = useState('')
  const [loudRef, setLoudRef] = useState(state.loudness_ref ?? -20)

  useEffect(() => {
    setLoudRef(state.loudness_ref ?? -20)
  }, [state.loudness_ref])

  useEffect(() => {
    if (!dragging && !muted) {
      setVol(tp.volume_db)
    }
  }, [tp.volume_db, dragging, muted])

  useEffect(() => {
    if (!showMonitors || !state.connected) {
      spectrumRef.current = null
      return
    }
    let alive = true
    let timer: number | undefined
    let lastMeterUpdate = 0
    const tick = async () => {
      try {
        const data = await api.getLive()
        if (!alive) return
        spectrumRef.current = data.spectrum
        const now = performance.now()
        if (now - lastMeterUpdate >= 100) {
          lastMeterUpdate = now
          setLive(data)
        }
      } catch {
        // ignore transient poll errors
      }
      if (alive) {
        timer = window.setTimeout(tick, 33) // ~30 Hz feed into 60 fps canvas
      }
    }
    tick()
    return () => {
      alive = false
      if (timer !== undefined) window.clearTimeout(timer)
    }
  }, [showMonitors, state.connected, state.host])

  const setMode = async (mode: 'corrected' | 'passthrough' | 'stop', profile?: string) => {
    setErrMsg('')
    setBusyMsg(profile ? `Loading ${profile}...` : `Switching to ${mode}...`)
    try {
      const res = await api.setPlaybackMode(mode, profile)
      if (!res.ok) setErrMsg(res.error || 'Failed to change playback mode')
      await onRefresh()
    } catch (e: any) {
      setErrMsg(e.message || 'Playback error')
    } finally {
      setBusyMsg('')
    }
  }

  const toggleSteer = async () => {
    const next = !state.surround_steer
    setErrMsg('')
    setBusyMsg(next ? 'Enabling 5.1 → 7.1 active steering...' : 'Switching to static 5.1 → 7.1 split...')
    try {
      const res = await api.setSurroundSteer(next)
      if (!res.ok) setErrMsg(res.error || 'Failed to toggle surround steering')
      await onRefresh()
    } catch (e: any) {
      setErrMsg(e.message || 'Steering toggle error')
    } finally {
      setBusyMsg('')
    }
  }

  const updateLoudness = async (enabled: boolean, refDb: number) => {
    setErrMsg('')
    setBusyMsg(enabled ? `Applying dynamic loudness (ref ${refDb} dB)...` : 'Disabling dynamic loudness...')
    try {
      const res = await api.setLoudness(enabled, refDb, activeProfile || undefined)
      if (!res.ok) setErrMsg(res.error || 'Failed to update dynamic loudness')
      await onRefresh()
    } catch (e: any) {
      setErrMsg(e.message || 'Loudness error')
    } finally {
      setBusyMsg('')
    }
  }

  const commitVolume = async (db: number) => {
    setVol(db)
    try {
      await api.setVolume(db)
    } catch (e: any) {
      setErrMsg(e.message || 'Failed to set volume')
    }
  }

  const toggleMute = async () => {
    if (!muted) {
      setPreMuteVol(vol)
      setMuted(true)
      await commitVolume(-60)
    } else {
      setMuted(false)
      await commitVolume(preMuteVol)
    }
  }

  const pushProfile = async (name: string) => {
    setErrMsg('')
    setBusyMsg(`Syncing '${name}' to ${state.host_label}...`)
    try {
      const res = await api.pushProfile(name, true)
      if (!res.ok) setErrMsg(res.error || 'Sync failed')
      await onRefresh(true)
    } catch (e: any) {
      setErrMsg(e.message || 'Sync failed')
    } finally {
      setBusyMsg('')
    }
  }

  // First-run / unconfigured onboarding gate
  if (state.connected && !state.configured) {
    return (
      <div className="max-w-2xl mx-auto py-16 px-6">
        <div className="rounded-lg studio-panel p-8 border-[#D4A359]/35">
          <div className="w-10 h-10 rounded-md bg-[#D4A359]/12 border border-[#D4A359]/35 text-[#E6BC78] flex items-center justify-center mb-5">
            <Settings className="w-5 h-5" />
          </div>
          <div className="text-[10px] font-semibold uppercase tracking-[0.2em] text-[#D4A359] mb-1">
            Initial Hardware Setup
          </div>
          <h1 className="text-xl font-semibold tracking-tight text-[#ECEAE4] mb-2">
            Configure speakers &amp; channels for {state.host_label}
          </h1>
          <p className="text-xs text-[#8C8F96] leading-relaxed mb-5">
            No output channels are mapped on this host yet. Wire your inputs and physical DAC ports
            once in <span className="text-[#ECEAE4]">System Setup</span> — after that, Antinode
            opens straight into Playback every time.
          </p>
          {state.why_not_configured && (
            <div className="mb-6 rounded-md studio-recessed px-3.5 py-2.5 text-[11px] font-mono-tech text-[#E5A93C]">
              {state.why_not_configured}
            </div>
          )}
          <button
            onClick={() => onNavigate('setup')}
            className="inline-flex items-center gap-2 rounded-md bg-[#D4A359] hover:bg-[#E6BC78] text-[#0C0D0F] font-semibold px-4 py-2.5 text-xs uppercase tracking-wider transition cursor-pointer"
          >
            Open System Setup
            <ArrowRight className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>
    )
  }

  const mode = tp.running ? tp.mode : 'stopped'
  const pg = tp.programme || {}
  const activeProfile = tp.profile || ''

  return (
    <div className="max-w-6xl mx-auto px-6 py-6 space-y-5">
      {(errMsg || busyMsg) && (
        <div
          className={`rounded-md border px-4 py-2 text-xs flex items-center justify-between ${
            errMsg
              ? 'border-[#E06C65]/40 bg-[#E06C65]/10 text-[#F1A39E]'
              : 'border-[#D4A359]/35 bg-[#D4A359]/10 text-[#E6BC78]'
          }`}
        >
          <span>{errMsg || busyMsg}</span>
          {errMsg && (
            <button onClick={() => setErrMsg('')} className="text-[11px] uppercase tracking-wider opacity-75 hover:opacity-100">
              Dismiss
            </button>
          )}
        </div>
      )}

      {/* Top Master Console: Transport + Hardware Fader */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        {/* Transport */}
        <div className="lg:col-span-7 rounded-lg studio-panel p-5 flex flex-col justify-between gap-4">
          <div className="flex items-start justify-between gap-3">
            <div>
              <div className="text-[10px] font-semibold tracking-[0.18em] uppercase text-[#7C8089]">
                Signal Path
              </div>
              <div className="mt-1.5 flex items-center gap-2.5">
                <span
                  className={`w-2 h-2 rounded-full ${
                    mode === 'corrected'
                      ? 'bg-[#4ADE80] shadow-[0_0_8px_rgba(74,222,128,0.7)]'
                      : mode === 'passthrough'
                      ? 'bg-[#E5A93C] shadow-[0_0_8px_rgba(229,169,60,0.6)]'
                      : 'bg-[#454952]'
                  }`}
                />
                <span className="text-lg font-medium tracking-tight text-[#ECEAE4]">
                  {mode === 'corrected'
                    ? activeProfile || 'Corrected'
                    : mode === 'passthrough'
                    ? 'Passthrough'
                    : 'Standby'}
                </span>
                {pg.playing && (
                  <span
                    className={`font-mono-tech text-[10px] px-2 py-0.5 rounded border ${
                      pg.narrowed
                        ? 'border-[#E5A93C]/40 bg-[#E5A93C]/10 text-[#E5A93C]'
                        : 'border-[#4ADE80]/30 bg-[#4ADE80]/10 text-[#4ADE80]'
                    }`}
                  >
                    {pg.playing}
                    {pg.name ? ` · ${pg.name}` : ''}
                  </span>
                )}
              </div>
            </div>
            {tp.headroom_db > 0.1 && (
              <div className="text-right">
                <div className="text-[9px] uppercase tracking-[0.16em] text-[#666A73]">Headroom</div>
                <div className="font-mono-tech text-xs text-[#D4A359] mt-0.5">
                  +{tp.headroom_db.toFixed(1)} dB
                </div>
              </div>
            )}
          </div>

          {/* Hardware-style 3-way transport switch */}
          <div className="grid grid-cols-3 gap-2.5">
            <button
              onClick={() => {
                if (mode === 'corrected') return
                setMode('corrected', activeProfile || state.profiles[0]?.name)
              }}
              className={`rounded-md border px-3.5 py-2.5 text-left transition cursor-pointer ${
                mode === 'corrected'
                  ? 'border-[#D4A359]/75 bg-[#D4A359]/12 text-[#ECEAE4] shadow-[inset_0_1px_0_rgba(230,188,120,0.2)]'
                  : 'border-[#22252A] bg-[#0F1114] hover:border-[#32363E] text-[#8C8F96] hover:text-[#ECEAE4]'
              }`}
            >
              <div className="flex items-center justify-between">
                <span className="text-[11px] font-semibold uppercase tracking-wider flex items-center gap-1.5">
                  <Play className="w-3 h-3" /> Corrected
                </span>
                <span
                  className={`w-1.5 h-1.5 rounded-full ${
                    mode === 'corrected' ? 'bg-[#4ADE80] shadow-[0_0_6px_#4ADE80]' : 'bg-[#2C2F36]'
                  }`}
                />
              </div>
              <div className="text-[10px] text-[#666A73] mt-1">Filters engaged</div>
            </button>

            <button
              onClick={() => {
                if (mode === 'passthrough') return
                setMode('passthrough')
              }}
              className={`rounded-md border px-3.5 py-2.5 text-left transition cursor-pointer ${
                mode === 'passthrough'
                  ? 'border-[#E5A93C]/70 bg-[#E5A93C]/12 text-[#ECEAE4]'
                  : 'border-[#22252A] bg-[#0F1114] hover:border-[#32363E] text-[#8C8F96] hover:text-[#ECEAE4]'
              }`}
            >
              <div className="flex items-center justify-between">
                <span className="text-[11px] font-semibold uppercase tracking-wider flex items-center gap-1.5">
                  <Radio className="w-3 h-3" /> Bypass
                </span>
                <span
                  className={`w-1.5 h-1.5 rounded-full ${
                    mode === 'passthrough' ? 'bg-[#E5A93C] shadow-[0_0_6px_#E5A93C]' : 'bg-[#2C2F36]'
                  }`}
                />
              </div>
              <div className="text-[10px] text-[#666A73] mt-1">Raw uncorrected</div>
            </button>

            <button
              onClick={() => {
                if (mode === 'stopped') return
                setMode('stop')
              }}
              className={`rounded-md border px-3.5 py-2.5 text-left transition cursor-pointer ${
                mode === 'stopped'
                  ? 'border-[#E06C65]/55 bg-[#E06C65]/10 text-[#ECEAE4]'
                  : 'border-[#22252A] bg-[#0F1114] hover:border-[#32363E] text-[#8C8F96] hover:text-[#ECEAE4]'
              }`}
            >
              <div className="flex items-center justify-between">
                <span className="text-[11px] font-semibold uppercase tracking-wider flex items-center gap-1.5">
                  <Square className="w-3 h-3" /> Standby
                </span>
                <span
                  className={`w-1.5 h-1.5 rounded-full ${
                    mode === 'stopped' ? 'bg-[#E06C65]' : 'bg-[#2C2F36]'
                  }`}
                />
              </div>
              <div className="text-[10px] text-[#666A73] mt-1">Halt output</div>
            </button>
          </div>

          {state.can_steer && (
            <div className="flex items-center justify-between gap-3 pt-2 border-t border-[#1E2025]">
              <div>
                <div className="text-[11px] font-medium text-[#ECEAE4]">
                  5.1 → 7.1 Active Surround Steering
                </div>
                <div className="text-[10px] text-[#666A73]">
                  16-band real-time rear-center &amp; ambience steering (5.3 ms) vs static −3 dB split
                </div>
              </div>
              <button
                onClick={toggleSteer}
                disabled={Boolean(busyMsg)}
                className={`inline-flex items-center gap-2 px-3 py-1.5 rounded-md border font-mono-tech text-[10px] uppercase tracking-wider transition cursor-pointer disabled:opacity-40 ${
                  state.surround_steer
                    ? 'border-[#4ADE80]/60 bg-[#4ADE80]/15 text-[#4ADE80]'
                    : 'border-[#262930] bg-[#0F1114] text-[#8C8F96] hover:text-[#ECEAE4]'
                }`}
              >
                <span
                  className={`w-1.5 h-1.5 rounded-full ${
                    state.surround_steer ? 'bg-[#4ADE80] shadow-[0_0_6px_#4ADE80]' : 'bg-[#3A3E48]'
                  }`}
                />
                {state.surround_steer ? 'Active' : 'Off (Static)'}
              </button>
            </div>
          )}

          {state.profiles.length > 0 && (
            <div className="space-y-2 pt-2 border-t border-[#1E2025]">
              <div className="flex items-center justify-between gap-3">
                <div>
                  <div className="text-[11px] font-medium text-[#ECEAE4]">
                    Dynamic Loudness Compensation
                  </div>
                  <div className="text-[10px] text-[#666A73]">
                    Lifts bass &amp; treble at quiet volumes below the reference level (Terhardt model)
                  </div>
                </div>
                <button
                  onClick={() => updateLoudness(!state.loudness, loudRef)}
                  disabled={Boolean(busyMsg)}
                  className={`inline-flex items-center gap-2 px-3 py-1.5 rounded-md border font-mono-tech text-[10px] uppercase tracking-wider transition cursor-pointer disabled:opacity-40 ${
                    state.loudness
                      ? 'border-[#4ADE80]/60 bg-[#4ADE80]/15 text-[#4ADE80]'
                      : 'border-[#262930] bg-[#0F1114] text-[#8C8F96] hover:text-[#ECEAE4]'
                  }`}
                >
                  <span
                    className={`w-1.5 h-1.5 rounded-full ${
                      state.loudness ? 'bg-[#4ADE80] shadow-[0_0_6px_#4ADE80]' : 'bg-[#3A3E48]'
                    }`}
                  />
                  {state.loudness ? 'Active' : 'Off'}
                </button>
              </div>
              {state.loudness && (
                <div className="flex items-center gap-3 pl-0.5">
                  <span className="text-[10px] text-[#7C8089] shrink-0">Reference level</span>
                  <input
                    type="range"
                    min={-35}
                    max={-5}
                    step={1}
                    value={loudRef}
                    onChange={(e) => setLoudRef(parseFloat(e.target.value))}
                    onMouseUp={(e) => updateLoudness(true, parseFloat((e.target as HTMLInputElement).value))}
                    onTouchEnd={(e) => updateLoudness(true, parseFloat((e.target as HTMLInputElement).value))}
                    className="flex-1 studio-slider"
                  />
                  <span className="font-mono-tech text-[10px] text-[#E6BC78] w-12 text-right">
                    {loudRef} dB
                  </span>
                </div>
              )}
            </div>
          )}
        </div>

        {/* Master Attenuation Fader */}
        <div className="lg:col-span-5 rounded-lg studio-panel p-5 flex flex-col justify-between gap-3">
          <div className="flex items-baseline justify-between">
            <div className="text-[10px] font-semibold tracking-[0.18em] uppercase text-[#7C8089]">
              Master Output
            </div>
            <div className="font-mono-tech text-2xl font-medium tracking-tight text-[#ECEAE4]">
              {muted ? (
                <span className="text-[#E06C65] text-lg uppercase tracking-widest">Muted</span>
              ) : (
                <>
                  {vol.toFixed(1)}
                  <span className="text-xs text-[#7C8089] ml-1">dB</span>
                </>
              )}
            </div>
          </div>

          <div className="space-y-1.5">
            <div className="flex items-center gap-3">
              <button
                onClick={toggleMute}
                className={`p-2 rounded-md border transition cursor-pointer ${
                  muted
                    ? 'border-[#E06C65]/60 bg-[#E06C65]/12 text-[#E06C65]'
                    : 'border-[#24272D] bg-[#0F1114] text-[#8C8F96] hover:text-[#ECEAE4] hover:border-[#343841]'
                }`}
                title={muted ? 'Unmute' : 'Mute'}
              >
                {muted ? <VolumeX className="w-4 h-4" /> : <Volume2 className="w-4 h-4" />}
              </button>
              <div className="flex-1 flex flex-col gap-1">
                <input
                  type="range"
                  min={-60}
                  max={0}
                  step={0.5}
                  value={muted ? -60 : vol}
                  onMouseDown={() => setDragging(true)}
                  onMouseUp={(e) => {
                    setDragging(false)
                    setMuted(false)
                    commitVolume(parseFloat((e.target as HTMLInputElement).value))
                  }}
                  onChange={(e) => {
                    setMuted(false)
                    setVol(parseFloat(e.target.value))
                  }}
                  className="w-full studio-fader"
                />
                <div className="flex justify-between font-mono-tech text-[9px] text-[#585C64] px-0.5 select-none">
                  <span>-60</span>
                  <span>-45</span>
                  <span>-30</span>
                  <span>-15</span>
                  <span>0 dB</span>
                </div>
              </div>
              <button
                onClick={() => {
                  setMuted(false)
                  commitVolume(0)
                }}
                className="px-2.5 py-1.5 font-mono-tech text-[10px] rounded-md border border-[#24272D] bg-[#0F1114] hover:border-[#343841] text-[#8C8F96] hover:text-[#ECEAE4] cursor-pointer"
              >
                0 dB
              </button>
            </div>
          </div>

          <div className="flex items-center justify-between text-[10px] text-[#666A73] pt-1 border-t border-[#1D2025]">
            <span>Mirrors hardware rotary encoder</span>
            {tp.clipped > 0 && (
              <span className="font-mono-tech text-[#E06C65] font-medium">
                {tp.clipped} CLIPPED
              </span>
            )}
          </div>
        </div>
      </div>

      {/* Dirac-style Filter Slots */}
      <div>
        <div className="flex items-center justify-between mb-3">
          <h2 className="text-[10px] font-semibold tracking-[0.18em] uppercase text-[#7C8089]">
            Filter Slots · {state.profiles.length}
          </h2>
          <button
            onClick={() => onNavigate('calibrate')}
            className="text-[11px] text-[#D4A359] hover:text-[#E6BC78] inline-flex items-center gap-1.5 cursor-pointer"
          >
            <Sliders className="w-3 h-3" /> Manage &amp; generate profiles
          </button>
        </div>

        {state.profiles.length === 0 ? (
          <div className="rounded-lg border border-dashed border-[#2A2D34] bg-[#111316] p-8 text-center">
            <p className="text-xs text-[#8C8F96] mb-4">
              No correction profiles saved yet. Measure your room to generate your first filter.
            </p>
            <button
              onClick={() => onNavigate('calibrate')}
              className="inline-flex items-center gap-2 rounded-md bg-[#D4A359] hover:bg-[#E6BC78] text-[#0C0D0F] font-semibold px-4 py-2 text-xs uppercase tracking-wider cursor-pointer"
            >
              Open Calibrate <ArrowRight className="w-3.5 h-3.5" />
            </button>
          </div>
        ) : (
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
            {state.profiles.map((p, idx) => {
              const isActive = p.name === activeProfile && mode === 'corrected'
              const needsSync = state.is_remote && (p.sync === 'a' || p.sync === 'differ')
              return (
                <div
                  key={p.name}
                  onClick={() => {
                    if (isActive) return
                    setMode('corrected', p.name)
                  }}
                  className={`group rounded-lg border p-4 transition cursor-pointer flex flex-col justify-between gap-3 ${
                    isActive
                      ? 'border-[#D4A359]/80 bg-gradient-to-b from-[#1D1B17] to-[#141518] shadow-[inset_0_1px_0_rgba(230,188,120,0.18)]'
                      : 'studio-panel hover:border-[#343841]'
                  }`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="font-mono-tech text-[10px] text-[#585C64]">
                          {String(idx + 1).padStart(2, '0')}
                        </span>
                        <span className="font-medium text-sm text-[#ECEAE4] truncate">
                          {p.name}
                        </span>
                      </div>
                      <div className="font-mono-tech text-[11px] text-[#7C8089] mt-1">
                        {p.target} · {p.latency}
                        {p.channels ? ` · ${p.channels}ch` : ''}
                      </div>
                    </div>
                    <span
                      className={`shrink-0 w-2 h-2 rounded-full mt-1.5 ${
                        isActive
                          ? 'bg-[#4ADE80] shadow-[0_0_8px_rgba(74,222,128,0.8)]'
                          : 'bg-[#25282F]'
                      }`}
                      title={isActive ? 'Engaged' : 'Standby'}
                    />
                  </div>

                  <div className="flex items-center justify-between text-[10px] pt-2 border-t border-[#1E2025]">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span
                        className={`font-mono-tech px-1.5 py-0.5 rounded border ${
                          p.usage === 'music'
                            ? 'text-[#E6BC78] bg-[#D4A359]/10 border-[#D4A359]/30'
                            : 'text-[#8ECAE6] bg-[#8ECAE6]/10 border-[#8ECAE6]/30'
                        }`}
                      >
                        {p.usage_label || (p.usage === 'music' ? 'Music' : 'Movies & Music')}
                      </span>
                      {p.lf_modes && (
                        <span className="font-mono-tech px-1.5 py-0.5 rounded border text-[#4ADE80] bg-[#4ADE80]/10 border-[#4ADE80]/30">
                          LF NULL
                        </span>
                      )}
                      {p.stale && (
                        <span className="font-mono-tech text-[#E5A93C] bg-[#E5A93C]/10 border border-[#E5A93C]/30 px-1.5 py-0.5 rounded">
                          OLDER ALGO
                        </span>
                      )}
                      {needsSync && (
                        <button
                          onClick={(e) => {
                            e.stopPropagation()
                            pushProfile(p.name)
                          }}
                          className="inline-flex items-center gap-1 font-mono-tech text-[#E6BC78] bg-[#D4A359]/12 hover:bg-[#D4A359]/22 border border-[#D4A359]/40 px-2 py-0.5 rounded cursor-pointer"
                        >
                          <Upload className="w-2.5 h-2.5" /> SYNC TO PI
                        </button>
                      )}
                      {!p.stale && !needsSync && state.is_remote && (
                        <span className="font-mono-tech text-[#585C64]">SYNCED</span>
                      )}
                      {!p.stale && !state.is_remote && (
                        <span className="font-mono-tech text-[#585C64]">LOCAL</span>
                      )}
                    </div>
                    {p.created && <span className="font-mono-tech text-[#585C64]">{p.created}</span>}
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </div>

      {/* Collapsible Live Analyzer */}
      <div className="rounded-lg studio-panel overflow-hidden">
        <button
          onClick={() => setShowMonitors((v) => !v)}
          className="w-full px-5 py-3 flex items-center justify-between text-left hover:bg-[#191B20] transition cursor-pointer"
        >
          <div className="flex items-center gap-2 text-[10px] font-semibold tracking-[0.18em] uppercase text-[#8C8F96]">
            <Activity className="w-3.5 h-3.5 text-[#D4A359]" />
            Real-Time Analyzer
          </div>
          <span className="font-mono-tech text-[10px] uppercase text-[#666A73]">
            {showMonitors ? 'Collapse' : 'Expand'}
          </span>
        </button>

        {showMonitors && (
          <div className="px-5 pb-5 pt-3 space-y-4 border-t border-[#1E2025]">
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div>
                <div className="flex justify-between font-mono-tech text-[10px] text-[#7C8089] mb-1.5">
                  <span>INPUT RMS</span>
                  <span className="text-[#ECEAE4]">
                    {live && live.capture_db > -90 ? `${live.capture_db.toFixed(1)} dBFS` : '-inf dBFS'}
                  </span>
                </div>
                <div className="h-2 rounded-sm studio-recessed overflow-hidden">
                  <div
                    className="h-full bg-gradient-to-r from-[#4ADE80] via-[#D4A359] to-[#E06C65] transition-all duration-150"
                    style={{ width: `${dbToPct(live?.capture_db ?? -60)}%` }}
                  />
                </div>
              </div>
              <div>
                <div className="flex justify-between font-mono-tech text-[10px] text-[#7C8089] mb-1.5">
                  <span>OUTPUT PEAK</span>
                  <span className="text-[#ECEAE4]">
                    {live && live.peak_db > -90 ? `${live.peak_db.toFixed(1)} dBFS` : '-inf dBFS'}
                  </span>
                </div>
                <div className="h-2 rounded-sm studio-recessed overflow-hidden">
                  <div
                    className="h-full bg-gradient-to-r from-[#7AA2D4] via-[#D4A359] to-[#E06C65] transition-all duration-150"
                    style={{ width: `${dbToPct(live?.peak_db ?? -60)}%` }}
                  />
                </div>
              </div>
            </div>

            <LiveSpectrum
              dataRef={spectrumRef}
              height={200}
              ymin={-42}
              ymax={18}
              emptyText="Awaiting live audio signal..."
            />
          </div>
        )}
      </div>
    </div>
  )
}
