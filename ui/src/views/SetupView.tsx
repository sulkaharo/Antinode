import { useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle,
  Bluetooth,
  Check,
  Grid,
  Network,
  Plus,
  RefreshCw,
  RotateCcw,
  Save,
  Trash2,
  Volume2,
} from 'lucide-react'
import { api } from '../api'
import type { BluetoothState, HardwareConfig, RoutingPayload } from '../types'

interface Props {
  hostLabel: string
  onSaved: () => Promise<void>
}

const DEFAULT_IN_LABELS = ['FL', 'FR', 'C', 'LFE', 'RL', 'RR', 'SL', 'SR']

function portLabel(ch: number): string {
  if (ch < 0) return '(unassigned)'
  return `Port ${Math.floor(ch / 2) + 1} ${ch % 2 === 0 ? 'L' : 'R'}`
}

function shortPort(ch: number): string {
  return `P${Math.floor(ch / 2) + 1}${ch % 2 === 0 ? 'L' : 'R'}`
}

export function SetupView({ hostLabel, onSaved }: Props) {
  const [payload, setPayload] = useState<RoutingPayload | null>(null)
  const [draft, setDraft] = useState<HardwareConfig | null>(null)
  const [dirty, setDirty] = useState(false)
  const [viewMode, setViewMode] = useState<'nodes' | 'matrix'>('nodes')
  const [selectedOut, setSelectedOut] = useState<number>(0)
  const [crossover, setCrossover] = useState<number>(80)
  const [saving, setSaving] = useState(false)
  const [banner, setBanner] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null)
  const [bt, setBt] = useState<BluetoothState | null>(null)
  const [btBusy, setBtBusy] = useState(false)

  const loadBt = async () => {
    try {
      const data = await api.getBluetooth()
      setBt(data)
    } catch {
      setBt({ available: false, adapter: {}, devices: [] })
    }
  }

  useEffect(() => {
    loadBt()
  }, [hostLabel])

  const load = async () => {
    try {
      const data = await api.getRouting()
      setPayload(data)
      setDraft(structuredClone(data.config))
      setDirty(false)
      const firstXo =
        data.config.strips.find((s) => s.lowpass)?.lowpass?.freq ??
        data.config.strips.find((s) => s.highpass)?.highpass?.freq ??
        80
      setCrossover(firstXo)
      if (data.config.strips.length > 0) {
        setSelectedOut(data.config.strips[0].out)
      }
    } catch (e: any) {
      setBanner({ kind: 'err', text: e.message || 'Failed to load routing' })
    }
  }

  useEffect(() => {
    load()
  }, [hostLabel])

  const mutate = (fn: (c: HardwareConfig) => void) => {
    setDraft((prev) => {
      if (!prev) return prev
      const next = structuredClone(prev)
      fn(next)
      return next
    })
    setDirty(true)
    setBanner(null)
  }

  const runPreset = async (body: Record<string, any>) => {
    if (!draft) return
    try {
      const res = await api.applyRoutingPreset({ ...body, config: draft, crossover })
      setDraft(res.config)
      setDirty(true)
      setBanner(null)
      if (res.config.strips.length > 0 && !res.config.strips.some((s) => s.out === selectedOut)) {
        setSelectedOut(res.config.strips[0].out)
      }
    } catch (e: any) {
      setBanner({ kind: 'err', text: e.message || 'Preset failed' })
    }
  }

  const save = async () => {
    if (!draft) return
    setSaving(true)
    setBanner(null)
    try {
      const res = await api.saveRouting(draft)
      if (!res.ok) {
        setBanner({ kind: 'err', text: res.error || res.problems?.[0] || 'Save failed' })
      } else {
        setDirty(false)
        setBanner({ kind: 'ok', text: `Saved and applied to ${hostLabel}` })
        await load()
        await onSaved()
      }
    } catch (e: any) {
      setBanner({ kind: 'err', text: e.message || 'Save failed' })
    } finally {
      setSaving(false)
    }
  }

  const hwOutOptions = useMemo(() => {
    if (!payload || !draft) return [] as Array<{ dev: string; ch: number; label: string }>
    const cards = payload.cards?.cards || []
    const enabled = Object.entries(draft.device_use || {})
      .filter(([, on]) => on)
      .map(([id]) => id)
    const devs =
      enabled.length > 0
        ? enabled
        : draft.playback_device
        ? [draft.playback_device]
        : cards.map((c) => c.id)
    const opts: Array<{ dev: string; ch: number; label: string }> = []
    for (const dev of devs) {
      const c = cards.find((x) => x.id === dev)
      const width = Math.max(c?.out || 0, dev.toLowerCase().includes('hifiberry') ? 8 : 2)
      for (let ch = 0; ch < width; ch++) {
        opts.push({
          dev,
          ch,
          label: devs.length === 1 ? `${portLabel(ch)} (ch ${ch})` : `${c?.name || dev} · ${portLabel(ch)}`,
        })
      }
    }
    return opts
  }, [payload, draft])

  if (!payload || !draft) {
    return (
      <div className="max-w-6xl mx-auto px-6 py-12 text-xs uppercase tracking-wider text-[#7C8089]">
        Loading hardware routing from {hostLabel}...
      </div>
    )
  }

  const strips = [...draft.strips].sort((a, b) => a.out - b.out)
  const selectedStrip = strips.find((s) => s.out === selectedOut) || strips[0]
  const nInputs = Math.max(2, draft.inputs || 8)
  const nOutputs = Math.max(8, ...strips.map((s) => (s.device_channel ?? s.out) + 1))

  const fl = strips.find((s) => s.out === 0)
  const fr = strips.find((s) => s.out === 1)
  const hasCenterStrip = strips.some(
    (s) =>
      s.out > 1 &&
      s.role !== 'sub' &&
      (['C', 'FC', 'CENTER', 'CENTRE'].includes((s.name || '').toUpperCase()) ||
        (s.sends.length === 1 && s.sends[0].input === 2))
  )
  const phantomOn =
    Boolean(fl && fr && !hasCenterStrip) &&
    fl!.sends.some((s) => s.input === 2) &&
    fr!.sends.some((s) => s.input === 2)

  // Derive the logical layout live from `draft`: e.g. 6 mains + sub + Phantom Center = 7.1
  const hasSub = strips.some((s) => s.role === 'sub')
  const logicalCount = strips.length + (phantomOn ? 1 : 0)
  const activeLayout = hasSub
    ? logicalCount === 3
      ? '2.1'
      : logicalCount === 4
      ? '3.1'
      : logicalCount === 5
      ? '4.1'
      : logicalCount === 6
      ? '5.1'
      : logicalCount === 8
      ? '7.1'
      : 'custom'
    : logicalCount === 2
    ? '2.0'
    : logicalCount === 4
    ? '4.0'
    : 'custom'
  const supportsPhantom = Boolean(
    fl && fr && (['3.1', '5.1', '7.1'].includes(activeLayout) || hasCenterStrip || phantomOn)
  )

  const toggleSend = (stOut: number, inCh: number) => {
    mutate((c) => {
      const st = c.strips.find((x) => x.out === stOut)
      if (!st) return
      const exists = st.sends.findIndex((s) => s.input === inCh)
      if (exists >= 0) {
        st.sends.splice(exists, 1)
      } else {
        const defGain = st.role === 'sub' ? (inCh === 3 ? 10.0 : -6.0) : inCh === 2 && stOut <= 1 ? -3.0 : 0.0
        st.sends.push({ input: inCh, gain_db: defGain, invert: false })
      }
    })
  }

  const updateSendGain = (stOut: number, inCh: number, gain: number) => {
    mutate((c) => {
      const st = c.strips.find((x) => x.out === stOut)
      const sd = st?.sends.find((s) => s.input === inCh)
      if (sd) sd.gain_db = Math.max(-24, Math.min(12, gain))
    })
  }

  const addSpeaker = () => {
    mutate((c) => {
      const nextOut = c.strips.reduce((m, s) => Math.max(m, s.out), -1) + 1
      const dev = c.playback_device || hwOutOptions[0]?.dev || ''
      c.strips.push({
        out: nextOut,
        name: `CH ${nextOut + 1}`,
        role: 'main',
        sends: [{ input: Math.min(nextOut, nInputs - 1), gain_db: 0.0 }],
        device: dev,
        device_channel: nextOut,
        gain_db: 0.0,
        delay_ms: 0.0,
      })
      c.outputs = Math.max(c.outputs, c.strips.length)
      setSelectedOut(nextOut)
    })
  }

  const removeSpeaker = (outIdx: number) => {
    if (strips.length <= 1) return
    mutate((c) => {
      const target = c.strips.find((s) => s.out === outIdx)
      const wasCenter = target && ['C', 'FC', 'CENTER', 'CENTRE'].includes(target.name.toUpperCase())
      c.strips = c.strips.filter((s) => s.out !== outIdx)
      c.outputs = c.strips.length
      if (wasCenter) {
        for (const front of c.strips.filter((s) => s.out === 0 || s.out === 1)) {
          if (!front.sends.some((s) => s.input === 2)) {
            front.sends.push({ input: 2, gain_db: -3.0 })
          }
        }
      }
    })
  }

  const rowH = 54
  const canvasH = Math.max(nInputs, strips.length, nOutputs) * rowH + 24
  const inY = (i: number) => 20 + i * rowH + 21
  const spY = (idx: number) => 20 + idx * rowH + 21
  const outY = (ch: number) => 20 + ch * rowH + 21

  return (
    <div className="max-w-7xl mx-auto px-6 py-6 pb-24 space-y-5">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <div className="text-[10px] font-semibold uppercase tracking-[0.2em] text-[#D4A359]">
            Hardware Patchbay
          </div>
          <h1 className="text-lg font-medium tracking-tight text-[#ECEAE4] mt-0.5">
            System Setup &amp; Channel Routing
          </h1>
        </div>

        <div className="inline-flex rounded-md bg-[#090A0C] border border-[#1E2025] p-0.5">
          <button
            onClick={() => setViewMode('nodes')}
            className={`inline-flex items-center gap-1.5 px-3 py-1 rounded text-[11px] font-medium uppercase tracking-wider transition cursor-pointer ${
              viewMode === 'nodes'
                ? 'bg-[#1D2026] text-[#E6BC78] border border-[#2E323B]'
                : 'text-[#7C8089] hover:text-[#ECEAE4] border border-transparent'
            }`}
          >
            <Network className="w-3 h-3" /> Patchbay
          </button>
          <button
            onClick={() => setViewMode('matrix')}
            className={`inline-flex items-center gap-1.5 px-3 py-1 rounded text-[11px] font-medium uppercase tracking-wider transition cursor-pointer ${
              viewMode === 'matrix'
                ? 'bg-[#1D2026] text-[#E6BC78] border border-[#2E323B]'
                : 'text-[#7C8089] hover:text-[#ECEAE4] border border-transparent'
            }`}
          >
            <Grid className="w-3 h-3" /> Matrix
          </button>
        </div>
      </div>

      {banner && (
        <div
          className={`rounded-md border px-4 py-2 text-xs ${
            banner.kind === 'ok'
              ? 'border-[#4ADE80]/35 bg-[#4ADE80]/10 text-[#86EFAC]'
              : 'border-[#E06C65]/40 bg-[#E06C65]/10 text-[#F1A39E]'
          }`}
        >
          {banner.text}
        </div>
      )}

      {/* Top Controls */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <div className="lg:col-span-7 rounded-lg studio-panel p-4 space-y-3.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-[10px] font-semibold uppercase tracking-[0.16em] text-[#7C8089]">
              Speaker Layout
            </span>
            <div className="flex flex-wrap gap-1.5">
              {payload.layouts.map((lk) => (
                <button
                  key={lk}
                  onClick={() => runPreset({ action: 'layout', layout: lk })}
                  className={`px-2.5 py-1 rounded font-mono-tech text-[11px] border transition cursor-pointer ${
                    activeLayout === lk
                      ? 'border-[#D4A359]/80 bg-[#D4A359]/15 text-[#E6BC78]'
                      : 'border-[#24272D] bg-[#0F1114] hover:border-[#343841] text-[#C9C7C0]'
                  }`}
                >
                  {lk}
                </button>
              ))}
              <button
                onClick={addSpeaker}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded text-[11px] border border-[#24272D] bg-[#0F1114] hover:border-[#D4A359]/60 text-[#D4A359] cursor-pointer"
              >
                <Plus className="w-3 h-3" /> Add
              </button>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-5 pt-2.5 border-t border-[#1E2025]">
            <div className="flex items-center gap-2.5">
              <span className="text-[11px] text-[#7C8089]">LR4 XO</span>
              <input
                type="range"
                min={40}
                max={150}
                step={5}
                value={crossover}
                onChange={(e) => {
                  const f = parseFloat(e.target.value)
                  setCrossover(f)
                  mutate((c) => {
                    for (const st of c.strips) {
                      if (st.lowpass) st.lowpass.freq = f
                      if (st.highpass) st.highpass.freq = f
                    }
                  })
                }}
                className="w-24 studio-slider"
              />
              <span className="font-mono-tech text-[11px] text-[#ECEAE4] w-11">
                {crossover} Hz
              </span>
            </div>

            {supportsPhantom && (
              <label className="inline-flex items-center gap-2 text-[11px] text-[#C9C7C0] cursor-pointer select-none">
                <button
                  type="button"
                  role="switch"
                  aria-checked={phantomOn}
                  onClick={() => runPreset({ action: 'phantom_center', enabled: !phantomOn })}
                  className={`relative w-8 h-4 rounded-full transition cursor-pointer border ${
                    phantomOn
                      ? 'bg-[#D4A359] border-[#E6BC78]'
                      : 'bg-[#090A0C] border-[#2C2F37]'
                  }`}
                >
                  <span
                    className={`absolute top-0.5 left-0.5 w-2.5 h-2.5 rounded-full bg-[#ECEAE4] transition-transform ${
                      phantomOn ? 'translate-x-4' : ''
                    }`}
                  />
                </button>
                <span>Phantom Center</span>
              </label>
            )}

            {strips.some((s) => s.role === 'sub') && (
              <button
                onClick={() => runPreset({ action: 'bass_manage' })}
                className="px-2.5 py-1 rounded text-[11px] border border-[#24272D] bg-[#0F1114] hover:border-[#D4A359]/60 text-[#C9C7C0] hover:text-[#ECEAE4] cursor-pointer"
              >
                Bass → Sub
              </button>
            )}
          </div>
        </div>

        {/* Capture & Format */}
        <div className="lg:col-span-5 rounded-lg studio-panel p-4 space-y-3">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div>
              <label className="block text-[10px] font-semibold uppercase tracking-[0.16em] text-[#7C8089] mb-1">
                Capture Input
              </label>
              <select
                value={draft.capture_device || ''}
                onChange={(e) =>
                  mutate((c) => {
                    c.capture_device = e.target.value
                  })
                }
                className="w-full rounded-md border border-[#24272D] bg-[#090A0C] px-2.5 py-1.5 text-xs text-[#ECEAE4]"
              >
                {payload.devices
                  .filter((d) => d.in > 0)
                  .map((d) => {
                    const id = d.source_device || d.name
                    const disp = d.source_label
                      ? `${d.source_label} (${d.in}ch)`
                      : `${d.name} (${d.in}ch)`
                    return (
                      <option key={id} value={id}>
                        {disp}
                      </option>
                    )
                  })}
                {draft.capture_device &&
                  !payload.devices.some(
                    (d) =>
                      (d.source_device || d.name) === draft.capture_device ||
                      d.name.includes(`(${draft.capture_device})`)
                  ) && (
                    <option value={draft.capture_device}>{draft.capture_device}</option>
                  )}
              </select>
            </div>

            <div>
              <label className="block text-[10px] font-semibold uppercase tracking-[0.16em] text-[#7C8089] mb-1">
                Program Format
              </label>
              <select
                value={draft.input_format || '7.1'}
                onChange={(e) => runPreset({ action: 'input_format', format: e.target.value })}
                className="w-full rounded-md border border-[#24272D] bg-[#090A0C] px-2.5 py-1.5 text-xs text-[#ECEAE4]"
              >
                {payload.input_formats.map((f) => (
                  <option key={f.key} value={f.key}>
                    {f.label}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="font-mono-tech text-[10px] text-[#666A73] flex items-center justify-between pt-0.5">
            <span>
              {nInputs} IN → {strips.length} CH
            </span>
            <span className="text-[#D4A359]">Select any speaker node to patch</span>
          </div>
        </div>
      </div>

      {/* Main Workspace */}
      {viewMode === 'nodes' ? (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 pb-6">
          {/* 3-Column Studio Patchbay with dot-grid & jack sockets */}
          <div className="lg:col-span-8 rounded-lg border border-[#22252A] patchbay-grid p-4 overflow-x-auto shadow-[inset_0_1px_6px_rgba(0,0,0,0.7)]">
            <div className="grid grid-cols-3 text-[10px] font-semibold uppercase tracking-[0.18em] text-[#666A73] px-2 mb-2">
              <div>Inputs</div>
              <div className="text-center">Logical Channels</div>
              <div className="text-right">DAC Outputs</div>
            </div>

            <div className="relative min-w-[660px]" style={{ height: canvasH }}>
              <svg
                className="absolute inset-0 w-full h-full pointer-events-none"
                viewBox={`0 0 800 ${canvasH}`}
                preserveAspectRatio="none"
              >
                {/* Input -> Speaker patch cables */}
                {strips.map((st, sIdx) => {
                  const isSel = st.out === selectedStrip?.out
                  return st.sends.map((sd) => {
                    const y1 = inY(sd.input)
                    const y2 = spY(sIdx)
                    const x1 = 218
                    const x2 = 290
                    return (
                      <g key={`in-${sd.input}-sp-${st.out}`}>
                        <path
                          d={`M ${x1} ${y1} C ${x1 + 36} ${y1}, ${x2 - 36} ${y2}, ${x2} ${y2}`}
                          fill="none"
                          stroke={isSel ? '#D4A359' : '#2C3038'}
                          strokeWidth={isSel ? 2.2 : 1.1}
                          strokeOpacity={isSel ? 0.95 : 0.5}
                        />
                        {isSel && (
                          <>
                            <circle cx={x1} cy={y1} r={3} fill="#E6BC78" />
                            <circle cx={x2} cy={y2} r={3} fill="#E6BC78" />
                          </>
                        )}
                      </g>
                    )
                  })
                })}

                {/* Speaker -> DAC Output patch cables */}
                {strips.map((st, sIdx) => {
                  const ch = st.device_channel ?? -1
                  if (ch < 0) return null
                  const isSel = st.out === selectedStrip?.out
                  const y1 = spY(sIdx)
                  const y2 = outY(ch)
                  const x1 = 510
                  const x2 = 582
                  return (
                    <g key={`sp-${st.out}-out-${ch}`}>
                      <path
                        d={`M ${x1} ${y1} C ${x1 + 36} ${y1}, ${x2 - 36} ${y2}, ${x2} ${y2}`}
                        fill="none"
                        stroke={isSel ? '#7AA2D4' : '#2C3038'}
                        strokeWidth={isSel ? 2.2 : 1.1}
                        strokeOpacity={isSel ? 0.95 : 0.5}
                      />
                      {isSel && (
                        <>
                          <circle cx={x1} cy={y1} r={3} fill="#93B8E8" />
                          <circle cx={x2} cy={y2} r={3} fill="#93B8E8" />
                        </>
                      )}
                    </g>
                  )
                })}
              </svg>

              {/* Column 1: Inputs */}
              <div className="absolute left-0 top-0 w-[27%] space-y-2.5 pt-5">
                {Array.from({ length: nInputs }).map((_, i) => {
                  const lbl = draft.input_labels?.[String(i)] || DEFAULT_IN_LABELS[i] || `IN ${i}`
                  const connectedToSel = selectedStrip?.sends.find((s) => s.input === i)
                  return (
                    <button
                      key={i}
                      onClick={() => selectedStrip && toggleSend(selectedStrip.out, i)}
                      title={`Click to patch IN ${i} -> ${selectedStrip?.name}`}
                      className={`w-full h-[42px] px-2.5 rounded-md border text-left flex items-center justify-between transition cursor-pointer ${
                        connectedToSel
                          ? 'border-[#D4A359]/70 bg-[#1B1915] text-[#ECEAE4]'
                          : 'border-[#22252A] bg-[#14161A] hover:border-[#32363E] text-[#8C8F96]'
                      }`}
                    >
                      <div className="flex items-center gap-2 min-w-0">
                        <span className="font-mono-tech text-[9px] px-1.5 py-0.5 rounded bg-[#090A0C] border border-[#1E2025] text-[#7C8089]">
                          {shortPort(i)}
                        </span>
                        <span className="text-xs font-medium truncate">
                          IN {i} · {lbl}
                        </span>
                      </div>
                      {connectedToSel && (
                        <span className="font-mono-tech text-[10px] text-[#E6BC78]">
                          {connectedToSel.gain_db >= 0 ? '+' : ''}
                          {connectedToSel.gain_db.toFixed(0)}dB
                        </span>
                      )}
                    </button>
                  )
                })}
              </div>

              {/* Column 2: Logical Speakers */}
              <div className="absolute left-[36.5%] top-0 w-[27%] space-y-2.5 pt-5">
                {strips.map((st) => {
                  const isSel = st.out === selectedStrip?.out
                  const flt = st.lowpass
                    ? `LP ${st.lowpass.freq}`
                    : st.highpass
                    ? `HP ${st.highpass.freq}`
                    : 'FULL'
                  return (
                    <button
                      key={st.out}
                      onClick={() => setSelectedOut(st.out)}
                      className={`w-full h-[42px] px-3 rounded-md border text-left flex items-center justify-between transition cursor-pointer ${
                        isSel
                          ? 'border-[#D4A359] bg-gradient-to-b from-[#1F1D18] to-[#16171B] text-[#ECEAE4] shadow-[inset_0_1px_0_rgba(230,188,120,0.2)]'
                          : 'border-[#24272D] bg-[#15171B] hover:border-[#343841] text-[#ECEAE4]'
                      }`}
                    >
                      <div className="min-w-0">
                        <div className="text-xs font-semibold flex items-center gap-1.5">
                          <span>{st.name}</span>
                          <span className="font-mono-tech text-[9px] uppercase text-[#666A73]">
                            {st.role}
                          </span>
                        </div>
                        <div className="font-mono-tech text-[9px] text-[#7C8089]">
                          {flt} · {st.gain_db.toFixed(1)}dB · {st.delay_ms.toFixed(1)}ms
                        </div>
                      </div>
                      <span className="font-mono-tech text-[10px] text-[#666A73]">
                        {st.sends.length}
                      </span>
                    </button>
                  )
                })}
              </div>

              {/* Column 3: Physical DAC Ports */}
              <div className="absolute right-0 top-0 w-[27%] space-y-2.5 pt-5">
                {Array.from({ length: nOutputs }).map((_, ch) => {
                  const assignedTo = strips.find((s) => (s.device_channel ?? -1) === ch)
                  const isSelPort = selectedStrip && (selectedStrip.device_channel ?? -1) === ch
                  return (
                    <button
                      key={ch}
                      onClick={() => {
                        if (!selectedStrip) return
                        mutate((c) => {
                          const st = c.strips.find((x) => x.out === selectedStrip.out)
                          if (st) {
                            st.device_channel = ch
                            if (!st.device && hwOutOptions[0]) st.device = hwOutOptions[0].dev
                          }
                        })
                      }}
                      title={`Route ${selectedStrip?.name} to ${portLabel(ch)}`}
                      className={`w-full h-[42px] px-3 rounded-md border text-left flex items-center justify-between transition cursor-pointer ${
                        isSelPort
                          ? 'border-[#7AA2D4] bg-[#151A22] text-[#ECEAE4]'
                          : assignedTo
                          ? 'border-[#24272D] bg-[#14161A] text-[#C9C7C0] hover:border-[#7AA2D4]/50'
                          : 'border-dashed border-[#22252A] bg-[#0E1013] text-[#585C64] hover:border-[#32363E]'
                      }`}
                    >
                      <span className="text-xs font-medium">{portLabel(ch)}</span>
                      <span className="font-mono-tech text-[10px] text-[#7C8089]">
                        {assignedTo ? assignedTo.name : `CH ${ch}`}
                      </span>
                    </button>
                  )
                })}
              </div>
            </div>
          </div>

          {/* Speaker Inspector */}
          {selectedStrip && (
            <div className="lg:col-span-4 rounded-lg studio-panel p-5 space-y-4 h-fit">
              <div className="flex items-center justify-between border-b border-[#1E2025] pb-3">
                <div>
                  <div className="text-[10px] font-semibold uppercase tracking-[0.18em] text-[#D4A359]">
                    Channel Strip
                  </div>
                  <div className="text-base font-semibold text-[#ECEAE4] mt-0.5">
                    {selectedStrip.name}
                  </div>
                </div>
                <div className="flex items-center gap-1.5">
                  <button
                    onClick={() =>
                      api.testTone(
                        selectedStrip.out,
                        selectedStrip.device,
                        selectedStrip.device_channel
                      )
                    }
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-md text-[11px] border border-[#262930] bg-[#0F1114] hover:border-[#D4A359]/60 text-[#ECEAE4] cursor-pointer"
                  >
                    <Volume2 className="w-3.5 h-3.5 text-[#D4A359]" /> Test
                  </button>
                  {strips.length > 1 && (
                    <button
                      onClick={() => removeSpeaker(selectedStrip.out)}
                      className="p-1.5 rounded-md border border-[#262930] bg-[#0F1114] hover:border-[#E06C65]/60 text-[#7C8089] hover:text-[#E06C65] cursor-pointer"
                      title="Remove speaker"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  )}
                </div>
              </div>

              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-[10px] uppercase tracking-wider text-[#7C8089] mb-1">
                    Label
                  </label>
                  <input
                    value={selectedStrip.name}
                    onChange={(e) =>
                      mutate((c) => {
                        const st = c.strips.find((x) => x.out === selectedStrip.out)
                        if (st) st.name = e.target.value
                      })
                    }
                    className="w-full rounded-md border border-[#24272D] bg-[#090A0C] px-2.5 py-1.5 text-xs text-[#ECEAE4]"
                  />
                </div>
                <div>
                  <label className="block text-[10px] uppercase tracking-wider text-[#7C8089] mb-1">
                    Role
                  </label>
                  <select
                    value={selectedStrip.role}
                    onChange={(e) =>
                      mutate((c) => {
                        const st = c.strips.find((x) => x.out === selectedStrip.out)
                        if (st) st.role = e.target.value
                      })
                    }
                    className="w-full rounded-md border border-[#24272D] bg-[#090A0C] px-2.5 py-1.5 text-xs text-[#ECEAE4]"
                  >
                    <option value="main">main (satellite / full)</option>
                    <option value="sub">sub (subwoofer)</option>
                    <option value="shaker">shaker (tactile)</option>
                  </select>
                </div>
              </div>

              <div>
                <label className="block text-[10px] uppercase tracking-wider text-[#7C8089] mb-1">
                  Physical DAC Output
                </label>
                <select
                  value={`${selectedStrip.device || ''}|${selectedStrip.device_channel ?? selectedStrip.out}`}
                  onChange={(e) => {
                    const [dev, chStr] = e.target.value.split('|')
                    mutate((c) => {
                      const st = c.strips.find((x) => x.out === selectedStrip.out)
                      if (st) {
                        st.device = dev
                        st.device_channel = parseInt(chStr, 10)
                      }
                    })
                  }}
                  className="w-full rounded-md border border-[#24272D] bg-[#090A0C] px-2.5 py-1.5 text-xs text-[#ECEAE4]"
                >
                  {hwOutOptions.map((o) => (
                    <option key={`${o.dev}|${o.ch}`} value={`${o.dev}|${o.ch}`}>
                      {o.label}
                    </option>
                  ))}
                  {!hwOutOptions.some(
                    (o) =>
                      o.dev === (selectedStrip.device || '') &&
                      o.ch === (selectedStrip.device_channel ?? selectedStrip.out)
                  ) && (
                    <option
                      value={`${selectedStrip.device || ''}|${selectedStrip.device_channel ?? selectedStrip.out}`}
                    >
                      {portLabel(selectedStrip.device_channel ?? selectedStrip.out)} (ch{' '}
                      {selectedStrip.device_channel ?? selectedStrip.out})
                    </option>
                  )}
                </select>
              </div>

              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-[10px] uppercase tracking-wider text-[#7C8089] mb-1">
                    Trim (dB)
                  </label>
                  <input
                    type="number"
                    step={0.5}
                    min={-24}
                    max={12}
                    value={Number((selectedStrip.gain_db || 0).toFixed(2))}
                    onChange={(e) =>
                      mutate((c) => {
                        const st = c.strips.find((x) => x.out === selectedStrip.out)
                        if (st) st.gain_db = parseFloat(e.target.value) || 0
                      })
                    }
                    className="w-full rounded-md border border-[#24272D] bg-[#090A0C] px-2.5 py-1.5 font-mono-tech text-xs text-[#ECEAE4]"
                  />
                </div>
                <div>
                  <label className="block text-[10px] uppercase tracking-wider text-[#7C8089] mb-1">
                    Delay (ms)
                  </label>
                  <input
                    type="number"
                    step={0.05}
                    min={0}
                    max={50}
                    value={Number((selectedStrip.delay_ms || 0).toFixed(2))}
                    onChange={(e) =>
                      mutate((c) => {
                        const st = c.strips.find((x) => x.out === selectedStrip.out)
                        if (st) st.delay_ms = Math.max(0, parseFloat(e.target.value) || 0)
                      })
                    }
                    className="w-full rounded-md border border-[#24272D] bg-[#090A0C] px-2.5 py-1.5 font-mono-tech text-xs text-[#ECEAE4]"
                  />
                </div>
              </div>

              <div>
                <div className="flex items-center justify-between mb-2">
                  <span className="text-[10px] font-semibold uppercase tracking-[0.16em] text-[#7C8089]">
                    Patched Inputs ({selectedStrip.sends.length})
                  </span>
                  <span className="text-[10px] text-[#585C64]">Click inputs left to toggle</span>
                </div>
                <div className="space-y-1.5 max-h-52 overflow-y-auto pr-1">
                  {selectedStrip.sends.map((sd) => {
                    const lbl =
                      draft.input_labels?.[String(sd.input)] ||
                      DEFAULT_IN_LABELS[sd.input] ||
                      `IN ${sd.input}`
                    return (
                      <div
                        key={sd.input}
                        className="rounded-md studio-recessed px-3 py-1.5 flex items-center justify-between gap-2"
                      >
                        <span className="font-mono-tech text-[11px] text-[#ECEAE4]">
                          IN {sd.input} · {lbl}
                        </span>
                        <div className="flex items-center gap-1.5">
                          <input
                            type="number"
                            step={0.5}
                            min={-24}
                            max={12}
                            value={Number((sd.gain_db || 0).toFixed(1))}
                            onChange={(e) =>
                              updateSendGain(
                                selectedStrip.out,
                                sd.input,
                                parseFloat(e.target.value) || 0
                              )
                            }
                            className="w-14 rounded border border-[#24272D] bg-[#14161A] px-1.5 py-0.5 font-mono-tech text-[11px] text-right text-[#ECEAE4]"
                          />
                          <span className="font-mono-tech text-[10px] text-[#666A73]">dB</span>
                          <button
                            onClick={() => toggleSend(selectedStrip.out, sd.input)}
                            className="text-xs text-[#666A73] hover:text-[#E06C65] px-1 cursor-pointer"
                            title="Unpatch"
                          >
                            ×
                          </button>
                        </div>
                      </div>
                    )
                  })}
                  {selectedStrip.sends.length === 0 && (
                    <div className="text-[11px] text-[#E5A93C] bg-[#E5A93C]/10 border border-[#E5A93C]/30 rounded-md px-3 py-2">
                      No inputs patched — click any Input node on the left.
                    </div>
                  )}
                </div>
              </div>
            </div>
          )}
        </div>
      ) : (
        <div className="rounded-lg studio-panel overflow-x-auto">
          <table className="w-full text-xs">
            <thead>
              <tr className="border-b border-[#22252A] text-[#7C8089] bg-[#101215]">
                <th className="text-left px-4 py-2.5 text-[10px] uppercase tracking-wider font-semibold">
                  Channel
                </th>
                {Array.from({ length: nInputs }).map((_, i) => (
                  <th key={i} className="px-2 py-2.5 text-center font-mono-tech text-[10px]">
                    <div>IN {i}</div>
                    <div className="text-[9px] text-[#585C64]">
                      {draft.input_labels?.[String(i)] || DEFAULT_IN_LABELS[i] || ''}
                    </div>
                  </th>
                ))}
                <th className="text-left px-4 py-2.5 text-[10px] uppercase tracking-wider font-semibold">
                  DAC Port
                </th>
                <th className="text-right px-4 py-2.5 text-[10px] uppercase tracking-wider font-semibold">
                  Trim / Delay
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#1C1E23]">
              {strips.map((st) => (
                <tr key={st.out} className="hover:bg-[#191B20]">
                  <td className="px-4 py-2 font-medium text-[#ECEAE4]">
                    {st.name}{' '}
                    <span className="font-mono-tech text-[10px] text-[#666A73]">({st.role})</span>
                  </td>
                  {Array.from({ length: nInputs }).map((_, i) => {
                    const sd = st.sends.find((s) => s.input === i)
                    return (
                      <td key={i} className="px-1.5 py-2 text-center">
                        <button
                          onClick={() => toggleSend(st.out, i)}
                          className={`w-11 h-6 rounded font-mono-tech text-[10px] border transition cursor-pointer ${
                            sd
                              ? 'border-[#D4A359]/70 bg-[#D4A359]/15 text-[#E6BC78]'
                              : 'border-[#202329] bg-[#090A0C] text-[#3E424B] hover:border-[#32363E]'
                          }`}
                        >
                          {sd ? `${sd.gain_db >= 0 ? '+' : ''}${sd.gain_db.toFixed(0)}` : '·'}
                        </button>
                      </td>
                    )
                  })}
                  <td className="px-4 py-2 text-[#C9C7C0] font-mono-tech text-[11px]">
                    {portLabel(st.device_channel ?? -1)}
                  </td>
                  <td className="px-4 py-2 text-right font-mono-tech text-[11px] text-[#7C8089]">
                    {st.gain_db.toFixed(1)} dB · {st.delay_ms.toFixed(2)} ms
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Bluetooth Audio Pairing & Paired Devices */}
      <div className="rounded-lg studio-panel p-5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <Bluetooth className="w-4 h-4 text-[#7AA2D4]" />
            <div>
              <h2 className="text-xs font-semibold uppercase tracking-[0.16em] text-[#ECEAE4]">
                Bluetooth Audio
              </h2>
              <p className="text-[11px] text-[#7C8089]">
                {bt?.available
                  ? `Adapter "${bt.adapter?.name || hostLabel}" — phones can pair directly when discoverable`
                  : 'Bluetooth management is available on the Raspberry Pi appliance (BlueZ).'}
              </p>
            </div>
          </div>
          {bt?.available && (
            <div className="flex items-center gap-2">
              <button
                onClick={async () => {
                  setBtBusy(true)
                  try {
                    const next = !(bt.adapter?.discoverable && bt.adapter?.pairable)
                    const res = await api.setBluetoothDiscoverable(next)
                    setBt(res)
                  } finally {
                    setBtBusy(false)
                  }
                }}
                disabled={btBusy}
                className={`inline-flex items-center gap-2 px-3 py-1.5 rounded-md border font-mono-tech text-[10px] uppercase tracking-wider transition cursor-pointer disabled:opacity-40 ${
                  bt.adapter?.discoverable && bt.adapter?.pairable
                    ? 'border-[#4ADE80]/60 bg-[#4ADE80]/15 text-[#4ADE80]'
                    : 'border-[#262930] bg-[#0F1114] text-[#8C8F96] hover:text-[#ECEAE4]'
                }`}
              >
                <span
                  className={`w-1.5 h-1.5 rounded-full ${
                    bt.adapter?.discoverable && bt.adapter?.pairable
                      ? 'bg-[#4ADE80] shadow-[0_0_6px_#4ADE80]'
                      : 'bg-[#3A3E48]'
                  }`}
                />
                {bt.adapter?.discoverable && bt.adapter?.pairable ? 'Discoverable' : 'Hidden'}
              </button>
              <button
                onClick={loadBt}
                disabled={btBusy}
                title="Refresh paired devices"
                className="p-1.5 rounded-md border border-[#262930] bg-[#0F1114] text-[#8C8F96] hover:text-[#ECEAE4] cursor-pointer disabled:opacity-40"
              >
                <RefreshCw className="w-3.5 h-3.5" />
              </button>
            </div>
          )}
        </div>

        {bt?.available && (
          <div className="pt-2 border-t border-[#1E2025]">
            {bt.devices.length === 0 ? (
              <div className="text-xs text-[#666A73] py-2">
                No Bluetooth devices paired yet. Enable Discoverable and connect from your phone.
              </div>
            ) : (
              <div className="divide-y divide-[#1C1F25]">
                {bt.devices.map((dev) => (
                  <div key={dev.mac} className="flex items-center justify-between gap-3 py-2">
                    <div className="min-w-0 flex items-center gap-2.5">
                      <span
                        className={`w-2 h-2 rounded-full shrink-0 ${
                          dev.connected
                            ? 'bg-[#4ADE80] shadow-[0_0_6px_#4ADE80]'
                            : 'bg-[#32363E]'
                        }`}
                      />
                      <div className="min-w-0">
                        <div className="text-xs font-medium text-[#ECEAE4] truncate">
                          {dev.name || dev.mac}
                        </div>
                        <div className="font-mono-tech text-[10px] text-[#666A73]">
                          {dev.mac} · {dev.connected ? 'Connected' : 'Paired'}
                        </div>
                      </div>
                    </div>
                    <button
                      onClick={async () => {
                        setBtBusy(true)
                        try {
                          const res = await api.forgetBluetooth(dev.mac)
                          setBt(res)
                        } finally {
                          setBtBusy(false)
                        }
                      }}
                      disabled={btBusy}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded border border-[#2A2D34] bg-[#0F1114] hover:border-[#E06C65]/60 hover:text-[#E06C65] text-[10px] font-mono-tech text-[#8C8F96] cursor-pointer disabled:opacity-40"
                    >
                      <Trash2 className="w-3 h-3" /> Forget
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </div>

      {/* Sticky Hardware Safety Footer */}
      <div className="fixed bottom-0 left-0 right-0 z-30 border-t border-[#22252A] bg-[#111316]/95 backdrop-blur px-6 py-3">
        <div className="max-w-7xl mx-auto flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2 text-xs">
            {payload.problems.length > 0 ? (
              <span className="inline-flex items-center gap-1.5 text-[#E06C65]">
                <AlertTriangle className="w-3.5 h-3.5" />
                {payload.problems[0]}
              </span>
            ) : dirty ? (
              <span className="text-[#E5A93C] font-medium">
                Unsaved routing draft — apply to push to {hostLabel}
              </span>
            ) : (
              <span className="inline-flex items-center gap-1.5 text-[#4ADE80] text-[11px] font-mono-tech">
                <Check className="w-3.5 h-3.5" /> ACTIVE ON {hostLabel.toUpperCase()}
              </span>
            )}
          </div>

          <div className="flex items-center gap-2">
            {dirty && (
              <button
                onClick={load}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md border border-[#2A2D34] bg-[#16181C] hover:border-[#3A3E48] text-xs font-medium text-[#ECEAE4] cursor-pointer"
              >
                <RotateCcw className="w-3.5 h-3.5" /> Discard
              </button>
            )}
            <button
              onClick={save}
              disabled={!dirty || saving}
              className={`inline-flex items-center gap-1.5 px-4 py-1.5 rounded-md text-xs font-semibold uppercase tracking-wider transition ${
                dirty && !saving
                  ? 'bg-[#D4A359] hover:bg-[#E6BC78] text-[#0C0D0F] cursor-pointer'
                  : 'bg-[#1A1C21] text-[#585C64] border border-[#24272D] cursor-not-allowed'
              }`}
            >
              <Save className="w-3.5 h-3.5" />
              {saving ? 'Applying...' : 'Save & Apply'}
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}
