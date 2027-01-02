import { useEffect, useState } from 'react'
import {
  ChevronDown,
  ChevronRight,
  Layers,
  Mic,
  Sparkles,
  Trash2,
  Upload,
} from 'lucide-react'
import { api, type VerifyOutcome } from '../api'
import { FreqChart, type PlotSeries } from '../components/FreqChart'
import type { AppState, MeasurementDetail, ProfileSummary } from '../types'
import {
  browserMicSupported,
  listBrowserMics,
  type BrowserMicDevice,
} from '../utils/browserMic'
import {
  runAutoTuneWithMic,
  runCaptureWithMic,
  runLevelCheckWithMic,
  runVerifyWithMic,
  type LevelCheckChannel,
  type MicSource,
} from '../utils/micSource'

interface Props {
  state: AppState
  onRefresh: (refreshSync?: boolean) => Promise<void>
}

const CHAN_COLORS = ['#7AA2D4', '#D4A359', '#B388D9', '#E06C65', '#4ADE80', '#E5C07B', '#E07A9F', '#9BA3AF']

export function CalibrateView({ state, onRefresh }: Props) {
  const [subTab, setSubTab] = useState<'design' | 'measure' | 'library'>('design')

  const [measName, setMeasName] = useState(state.measurements[0] || '')
  const [target, setTarget] = useState('Vocal clarity')
  const [strength, setStrength] = useState(100)
  const [maxBoost, setMaxBoost] = useState(6.0)
  const [usage, setUsage] = useState<'movies_music' | 'music'>('movies_music')
  const [lfModeControl, setLfModeControl] = useState(false)
  const [lfXoHz, setLfXoHz] = useState(120)
  const [lfNote, setLfNote] = useState('')
  const [profileName, setProfileName] = useState(
    state.measurements[0] ? `${state.measurements[0]} (Vocal clarity)` : ''
  )
  const [customProfileName, setCustomProfileName] = useState(false)
  const [pushOnSave, setPushOnSave] = useState(state.is_remote)
  const [jobMsg, setJobMsg] = useState('')
  const [jobPct, setJobPct] = useState<number | null>(null)
  const [jobElapsed, setJobElapsed] = useState<number | null>(null)
  const [designBA, setDesignBA] = useState<{ f: number[]; before: number[]; after: number[]; target: number[] } | null>(null)
  const [verPct, setVerPct] = useState<number | null>(null)
  const [verMsg, setVerMsg] = useState('')
  const [verResult, setVerResult] = useState<VerifyOutcome | null>(null)
  const [refining, setRefining] = useState(false)
  const [refineSummary, setRefineSummary] = useState<{
    pass: number
    saved: string
    pushed: boolean
    maxTrimDb: number
    changes: Array<{ out: number; name: string; rms_db: number; max_db: number }>
  } | null>(null)

  const [measDetail, setMeasDetail] = useState<MeasurementDetail | null>(null)
  const [loadingMeas, setLoadingMeas] = useState(false)
  const [expandedFinding, setExpandedFinding] = useState<number | null>(0)

  // Live USB Mic Capture state
  const [mSetup, setMSetup] = useState<{
    host_label: string
    mics: Array<{ name: string; in: number; is_umik: boolean }>
    speakers: Array<{ out: number; name: string; role: string }>
    cal_files: string[]
    captured_positions: number
  } | null>(null)
  const [selMic, setSelMic] = useState('')
  const [selCal, setSelCal] = useState('')
  const [sweepDur, setSweepDur] = useState(4)
  const [targetSeats, setTargetSeats] = useState<1 | 3 | 5>(5)
  const [capPct, setCapPct] = useState<number | null>(null)
  const [capMsg, setCapMsg] = useState('')
  const [lvlPct, setLvlPct] = useState<number | null>(null)
  const [lvlResults, setLvlResults] = useState<LevelCheckChannel[]>([])
  const [lvlSweepDb, setLvlSweepDb] = useState<number | null>(null)
  const [saveMeasName, setSaveMeasName] = useState('')
  const [saveParent, setSaveParent] = useState('')
  const [saveNote, setSaveNote] = useState('')
  const [micMode, setMicMode] = useState<'engine' | 'browser'>('engine')
  const [browserMics, setBrowserMics] = useState<BrowserMicDevice[]>([])
  const [selBrowserMic, setSelBrowserMic] = useState('')
  const [browserMicErr, setBrowserMicErr] = useState('')
  const [targetCurve, setTargetCurve] = useState<{
    name: string
    description: string
    f: number[]
    db: number[]
  } | null>(null)

  useEffect(() => {
    if (!customProfileName && measName) {
      setProfileName(`${measName} (${target})`)
    }
  }, [measName, target, customProfileName])

  useEffect(() => {
    if (!target) return
    api
      .getTargetCurve(target)
      .then(setTargetCurve)
      .catch(() => setTargetCurve(null))
  }, [target])

  const loadMeasureSetup = async () => {
    try {
      const s = await api.getMeasureSetup()
      setMSetup(s)
      setLvlSweepDb(s.excitation_dbfs ?? null)
      if (!selMic && s.mics.length > 0) setSelMic(s.mics[0].name)
      if (!selCal && s.cal_files.length > 0) setSelCal(s.cal_files[0])
      // On HTTPS without a USB UMIK attached to the engine, default to Browser Mic
      if (browserMicSupported() && !s.mics.some((m) => m.is_umik)) {
        setMicMode('browser')
      }
    } catch {
      // ignore
    }
  }

  useEffect(() => {
    loadMeasureSetup()
  }, [subTab])

  const handleCalUpload = async (file: File | undefined) => {
    if (!file) return
    const text = await file.text()
    const res = await api.uploadCal(file.name, text)
    if (res.ok && res.filename) {
      setSelCal(res.filename)
      setCapMsg(`Uploaded calibration: ${res.filename}`)
      await loadMeasureSetup()
    } else {
      setCapMsg(res.error || 'Calibration upload failed')
    }
  }

  const loadBrowserMics = async () => {
    setBrowserMicErr('')
    if (!browserMicSupported()) {
      setBrowserMics([])
      setBrowserMicErr('Browser mic requires HTTPS (or localhost).')
      return
    }
    try {
      const list = await listBrowserMics()
      setBrowserMics(list)
      if (!selBrowserMic && list.length > 0) setSelBrowserMic(list[0].deviceId)
      if (list.length === 0) setBrowserMicErr('No browser microphone detected.')
    } catch (e: any) {
      setBrowserMicErr(e?.message || 'Microphone permission denied in browser.')
    }
  }

  const activeMic: MicSource | null =
    micMode === 'browser'
      ? browserMicSupported()
        ? { kind: 'browser', id: selBrowserMic }
        : null
      : selMic
      ? { kind: 'engine', id: selMic }
      : null

  const runLevelCheck = async () => {
    if (!activeMic) return
    setLvlPct(0)
    setLvlResults([])
    setLvlSweepDb(null)
    try {
      const outcome = await runLevelCheckWithMic(
        activeMic,
        mSetup?.speakers?.length || 8,
        (pct, msg) => {
          setLvlPct(pct)
          setCapMsg(msg)
        }
      )
      setLvlResults(outcome.channels)
      setLvlSweepDb(outcome.excitationDbfs)
      setCapMsg(
        `Levels matched (${outcome.channels.length} speakers` +
          (outcome.excitationDbfs !== null ? ` · sweep ${outcome.excitationDbfs.toFixed(0)} dBFS` : '') +
          (outcome.applied ? ' · trims applied' : '') +
          ')'
      )
    } catch (e: any) {
      setCapMsg(`Level check failed: ${e?.message || e}`)
    } finally {
      setLvlPct(null)
    }
  }

  const runCapturePosition = async () => {
    if (!activeMic) return
    setCapPct(0)
    try {
      const { capturedPositions } = await runCaptureWithMic(
        activeMic,
        {
          duration: sweepDur,
          calFile: selCal,
          nSpeakers: mSetup?.speakers?.length || 8,
        },
        (pct, msg) => {
          setCapPct(pct)
          setCapMsg(msg)
        }
      )
      setCapMsg(`Captured position ${capturedPositions}`)
      await loadMeasureSetup()
    } catch (e: any) {
      setCapMsg(`Capture failed: ${e?.message || e}`)
    } finally {
      setCapPct(null)
    }
  }

  const saveCapturedMeasurement = async () => {
    const nm = saveMeasName.trim()
    if (!nm && !saveParent) return
    const res = await api.saveMeasurement(nm, { parent: saveParent, note: saveNote.trim() })
    if (res.ok) {
      const savedName = res.name || nm
      setCapMsg(`Saved measurement '${savedName}'`)
      setSaveMeasName('')
      setSaveParent('')
      setSaveNote('')
      setMeasName(savedName)
      await onRefresh(false)
      await loadMeasureSetup()
    } else {
      setCapMsg(res.error || 'Save failed')
    }
  }

  const [selProf, setSelProf] = useState<string>(state.profiles[0]?.name || '')
  const [libChanFilter, setLibChanFilter] = useState<number | 'all'>('all')
  const [profCurves, setProfCurves] = useState<Awaited<ReturnType<typeof api.getProfileCurves>> | null>(null)

  useEffect(() => {
    if (!measName && state.measurements.length > 0) setMeasName(state.measurements[0])
  }, [state.measurements, measName])

  useEffect(() => {
    if (subTab === 'measure' && measName) {
      setLoadingMeas(true)
      api
        .getMeasurement(measName)
        .then(setMeasDetail)
        .catch(() => setMeasDetail(null))
        .finally(() => setLoadingMeas(false))
    }
  }, [subTab, measName])

  useEffect(() => {
    if (subTab === 'library' && selProf) {
      api
        .getProfileCurves(selProf)
        .then((d) => setProfCurves(d))
        .catch(() => setProfCurves(null))
    }
  }, [subTab, selProf])

  const runDesign = async () => {
    if (!measName) return
    setJobPct(0)
    setJobMsg('Starting design...')
    try {
      const { job_id } = await api.startDesign({
        measurement: measName,
        target,
        strength: strength / 100,
        max_boost: maxBoost,
        usage,
        realization: usage === 'music' ? 'fir' : 'parallel',
        lf_mode_control: lfModeControl,
        lf_xo_hz: lfXoHz,
        save_name: profileName.trim(),
        push: pushOnSave && Boolean(profileName.trim()),
      })
      const poll = window.setInterval(async () => {
        try {
          const j = await api.getJob(job_id)
          setJobPct(Math.round((j.progress || 0) * 100))
          setJobMsg(j.message)
          if (typeof j.elapsed_s === 'number') setJobElapsed(j.elapsed_s)
          if (j.status === 'done' || j.status === 'error') {
            window.clearInterval(poll)
            setJobPct(null)
            if (j.result?.before_after) setDesignBA(j.result.before_after)
            if (j.result?.lf_report) {
              const r = j.result.lf_report
              if (r.n_nullable > 0) {
                const adm = Array.isArray(r.admitted_hz) && r.admitted_hz.length
                  ? ` (${r.admitted_hz.map((f: number) => `${f} Hz`).join(', ')})`
                  : ''
                setLfNote(`Spatial LF: nulled ${r.n_nullable} of ${r.n_total} modes${adm}, effort +${r.effort_db ?? 0} dB`)
              } else {
                setLfNote(r.note || 'Spatial LF: no modes confidently nullable from these sources.')
              }
            } else {
              setLfNote('')
            }
            if (j.status === 'done' && profileName.trim()) {
              await onRefresh(true)
            }
          }
        } catch {
          window.clearInterval(poll)
          setJobPct(null)
        }
      }, 250)
    } catch (e: any) {
      setJobPct(null)
      setJobMsg(e.message || 'Design failed')
    }
  }

  const runVerify = async () => {
    const mic: MicSource | null =
      activeMic || (browserMicSupported() ? { kind: 'browser', id: selBrowserMic } : null)
    if (!mic) {
      setVerMsg('Select a microphone in Measurements (or open over HTTPS for Browser Mic).')
      return
    }
    setVerPct(0)
    setVerMsg('Starting verification sweep...')
    try {
      const outcome = await runVerifyWithMic(
        mic,
        {
          duration: 3,
          calFile: selCal,
          target,
          nSpeakers: mSetup?.speakers?.length || 8,
        },
        (pct, msg) => {
          setVerPct(pct)
          setVerMsg(msg)
        }
      )
      setVerResult(outcome)
      setVerMsg(
        outcome.dev_target != null
          ? `Verified: ${outcome.dev_target.toFixed(2)} dB RMS from target` +
              (outcome.dev_sum != null ? ` · Sum ${outcome.dev_sum.toFixed(2)} dB` : '')
          : 'Verification complete'
      )
    } catch (e: any) {
      setVerMsg(`Verify failed: ${e?.message || e}`)
    } finally {
      setVerPct(null)
    }
  }

  const runAutoTune = async () => {
    const mic: MicSource | null =
      activeMic || (browserMicSupported() ? { kind: 'browser', id: selBrowserMic } : null)
    if (!mic) {
      setVerMsg('Select a microphone in Measurements (or open over HTTPS for Browser Mic).')
      return
    }
    setVerPct(0)
    setVerMsg('Starting closed-loop Auto-Tune...')
    try {
      const summary = await runAutoTuneWithMic(
        mic,
        {
          duration: 3,
          calFile: selCal,
          target,
          saveName: profileName.trim() || undefined,
          nSpeakers: mSetup?.speakers?.length || 8,
          maxPasses: 3,
        },
        (pct, msg) => {
          setVerPct(pct)
          setVerMsg(msg)
        },
        (v) => setVerResult(v)
      )
      setVerResult(summary.lastVerify)
      if (summary.lastBeforeAfter) setDesignBA(summary.lastBeforeAfter)
      if (summary.lastRefine) setRefineSummary(summary.lastRefine)
      const deltaStr =
        summary.initialScore != null && summary.finalScore != null
          ? ` (${summary.initialScore.toFixed(2)} → ${summary.finalScore.toFixed(2)} dB RMS)`
          : ''
      setVerMsg(`Auto-Tune finished${deltaStr}: ${summary.stoppedReason}`)
      await onRefresh(true)
    } catch (e: any) {
      setVerMsg(`Auto-Tune failed: ${e?.message || e}`)
    } finally {
      setVerPct(null)
    }
  }

  const runRefine = async () => {
    setRefining(true)
    setVerMsg('Refining filters from measured residual...')
    try {
      const res = await api.refineFromVerify({
        save_name: profileName.trim() || undefined,
        target,
      })
      if (!res.ok) throw new Error(res.error || 'Refine failed')
      if (res.before_after) setDesignBA(res.before_after)
      setRefineSummary({
        pass: res.refine_passes || 1,
        saved: res.saved || '',
        pushed: Boolean(res.pushed),
        maxTrimDb: res.max_trim_db ?? 0,
        changes: res.changes || [],
      })
      setVerMsg(
        `Refined (pass ${res.refine_passes || 1}, max ±${(res.max_trim_db ?? 0).toFixed(1)} dB)` +
          (res.saved ? ` · saved '${res.saved}'` : '') +
          (res.pushed ? ' & reloaded on engine' : '') +
          ' — run Verify Correction again to measure the improvement.'
      )
      await onRefresh(true)
    } catch (e: any) {
      setVerMsg(`Refine failed: ${e?.message || e}`)
    } finally {
      setRefining(false)
    }
  }

  const activeLibProf: ProfileSummary | undefined = state.profiles.find((p) => p.name === selProf)

  return (
    <div className="max-w-6xl mx-auto px-6 py-6 space-y-5">
      {/* Sub-navigation */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <div className="text-[10px] font-semibold uppercase tracking-[0.2em] text-[#D4A359]">
            Acoustic Calibration
          </div>
          <h1 className="text-lg font-medium tracking-tight text-[#ECEAE4] mt-0.5">
            Measure, Design &amp; Profile Library
          </h1>
        </div>

        <div className="inline-flex rounded-md bg-[#090A0C] border border-[#1E2025] p-0.5">
          {(
            [
              ['design', 'Generate', Sparkles],
              ['measure', 'Measurements', Mic],
              ['library', `Library (${state.profiles.length})`, Layers],
            ] as const
          ).map(([id, label, Icon]) => (
            <button
              key={id}
              onClick={() => setSubTab(id)}
              className={`inline-flex items-center gap-1.5 px-3 py-1 rounded text-[11px] font-medium uppercase tracking-wider transition cursor-pointer ${
                subTab === id
                  ? 'bg-[#1D2026] text-[#E6BC78] border border-[#2E323B]'
                  : 'text-[#7C8089] hover:text-[#ECEAE4] border border-transparent'
              }`}
            >
              <Icon className="w-3 h-3" />
              {label}
            </button>
          ))}
        </div>
      </div>

      {/* 1. Generate Profile */}
      {subTab === 'design' && (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
          <div className="lg:col-span-5 rounded-lg studio-panel p-5 space-y-4">
            <div>
              <label className="block text-[10px] font-semibold uppercase tracking-[0.16em] text-[#7C8089] mb-1.5">
                01 · Source Measurement
              </label>
              <select
                value={measName}
                onChange={(e) => setMeasName(e.target.value)}
                className="w-full rounded-md border border-[#24272D] bg-[#090A0C] px-3 py-2 text-xs text-[#ECEAE4]"
              >
                {state.measurements.length === 0 ? (
                  <option value="">No saved measurements yet</option>
                ) : (
                  state.measurements.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))
                )}
              </select>
              {state.measurements.length === 0 && (
                <div className="mt-2 flex items-center justify-between gap-2 rounded-md border border-[#D4A359]/30 bg-[#D4A359]/8 px-3 py-2 text-[11px] text-[#E6BC78]">
                  <span>Capture a room measurement with a USB mic first.</span>
                  <button
                    type="button"
                    onClick={() => setSubTab('measure')}
                    className="shrink-0 font-semibold underline cursor-pointer"
                  >
                    Measure →
                  </button>
                </div>
              )}
            </div>

            <div>
              <label className="block text-[10px] font-semibold uppercase tracking-[0.16em] text-[#7C8089] mb-2">
                02 · Target Curve
              </label>
              <div className="flex flex-wrap gap-1.5">
                {state.targets.map((t) => (
                  <button
                    key={t}
                    onClick={() => setTarget(t)}
                    className={`px-2.5 py-1 rounded text-[11px] font-medium border transition cursor-pointer ${
                      target === t
                        ? 'border-[#D4A359]/80 bg-[#D4A359]/15 text-[#E6BC78]'
                        : 'border-[#24272D] bg-[#0F1114] hover:border-[#343841] text-[#C9C7C0]'
                    }`}
                  >
                    {t}
                  </button>
                ))}
              </div>
              {targetCurve?.description && (
                <div className="mt-2 text-[11px] text-[#7C8089] leading-snug">
                  {targetCurve.description}
                </div>
              )}
            </div>

            <div className="grid grid-cols-2 gap-4 pt-1">
              <div>
                <div className="flex justify-between text-[11px] mb-1.5">
                  <span className="text-[#7C8089]">Strength</span>
                  <span className="font-mono-tech text-[#ECEAE4]">{strength}%</span>
                </div>
                <input
                  type="range"
                  min={25}
                  max={100}
                  step={5}
                  value={strength}
                  onChange={(e) => setStrength(parseInt(e.target.value, 10))}
                  className="w-full studio-slider"
                />
              </div>
              <div>
                <div className="flex justify-between text-[11px] mb-1.5">
                  <span className="text-[#7C8089]">Max Boost</span>
                  <span className="font-mono-tech text-[#ECEAE4]">+{maxBoost.toFixed(1)} dB</span>
                </div>
                <input
                  type="range"
                  min={3}
                  max={9}
                  step={0.5}
                  value={maxBoost}
                  onChange={(e) => setMaxBoost(parseFloat(e.target.value))}
                  className="w-full studio-slider"
                />
              </div>
            </div>

            <div>
              <label className="block text-[10px] font-semibold uppercase tracking-[0.16em] text-[#7C8089] mb-1.5">
                03 · Intended Use
              </label>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                <button
                  type="button"
                  onClick={() => setUsage('movies_music')}
                  className={`rounded-md border p-2.5 text-left transition cursor-pointer ${
                    usage === 'movies_music'
                      ? 'border-[#D4A359] bg-[#1F1C16]'
                      : 'border-[#24272D] bg-[#090A0C] hover:border-[#3A3E47]'
                  }`}
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className="text-xs font-semibold text-[#ECEAE4]">Movies &amp; Music</span>
                    <span className="font-mono-tech text-[9px] text-[#4ADE80] bg-[#4ADE80]/10 border border-[#4ADE80]/30 px-1.5 py-0.5 rounded">
                      0 ms
                    </span>
                  </div>
                  <p className="text-[11px] text-[#8C8F96] mt-1 leading-snug">
                    Zero-latency fixed-pole filters so dialogue stays in lip-sync with TV and movies.
                  </p>
                </button>
                <button
                  type="button"
                  onClick={() => setUsage('music')}
                  className={`rounded-md border p-2.5 text-left transition cursor-pointer ${
                    usage === 'music'
                      ? 'border-[#D4A359] bg-[#1F1C16]'
                      : 'border-[#24272D] bg-[#090A0C] hover:border-[#3A3E47]'
                  }`}
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className="text-xs font-semibold text-[#ECEAE4]">Music Only</span>
                    <span className="font-mono-tech text-[9px] text-[#E6BC78] bg-[#D4A359]/10 border border-[#D4A359]/30 px-1.5 py-0.5 rounded">
                      FIR · ~22 ms
                    </span>
                  </div>
                  <p className="text-[11px] text-[#8C8F96] mt-1 leading-snug">
                    Mixed-phase FIR for deeper phase correction. Adds filter delay (can lag TV lip-sync).
                  </p>
                </button>
              </div>
            </div>

            <div className="rounded-md border border-[#24272D] bg-[#090A0C] p-3 space-y-2">
              <label className="flex items-start gap-2.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={lfModeControl}
                  onChange={(e) => setLfModeControl(e.target.checked)}
                  className="mt-0.5 accent-[#D4A359]"
                />
                <div className="min-w-0">
                  <div className="text-xs font-semibold text-[#ECEAE4]">
                    Spatial LF Mode Control{' '}
                    <span className="font-mono-tech text-[9px] text-[#7C8089] font-normal ml-1">
                      OPTIONAL · MULTI-SOURCE BASS
                    </span>
                  </div>
                  <p className="text-[11px] text-[#8C8F96] mt-0.5 leading-snug">
                    Drives 2+ bass sources orthogonally to avoid exciting room modes. Useful with multiple subwoofers or full-range mains + sub; off by default for single-sub crossover setups.
                  </p>
                </div>
              </label>
              {lfModeControl && (
                <div className="pl-6 pt-1 flex items-center gap-3">
                  <span className="text-[11px] text-[#8C8F96]">LF upper bound</span>
                  <input
                    type="range"
                    min={80}
                    max={200}
                    step={5}
                    value={lfXoHz}
                    onChange={(e) => setLfXoHz(parseInt(e.target.value, 10))}
                    className="flex-1 studio-slider"
                  />
                  <span className="font-mono-tech text-[11px] text-[#E6BC78] w-14 text-right">
                    {lfXoHz} Hz
                  </span>
                </div>
              )}
            </div>

            <div>
              <label className="block text-[10px] font-semibold uppercase tracking-[0.16em] text-[#7C8089] mb-1.5">
                04 · Profile Name (optional)
              </label>
              <input
                placeholder="e.g. 7.1 (Vocal clarity) — leave blank for preview only"
                value={profileName}
                onChange={(e) => {
                  setCustomProfileName(true)
                  setProfileName(e.target.value)
                }}
                className="w-full rounded-md border border-[#24272D] bg-[#090A0C] px-3 py-2 text-xs text-[#ECEAE4] placeholder:text-[#4F535C]"
              />
              {state.is_remote && (
                <label className="mt-2 inline-flex items-center gap-2 text-[11px] text-[#8C8F96] cursor-pointer">
                  <input
                    type="checkbox"
                    checked={pushOnSave}
                    onChange={(e) => setPushOnSave(e.target.checked)}
                    className="accent-[#D4A359]"
                  />
                  Send &amp; play on {state.host_label} after saving
                </label>
              )}
            </div>

            <button
              onClick={runDesign}
              disabled={!measName || jobPct !== null}
              className="w-full rounded-md bg-[#D4A359] hover:bg-[#E6BC78] disabled:bg-[#1A1C21] disabled:text-[#585C64] text-[#0C0D0F] font-semibold py-2.5 text-xs uppercase tracking-wider transition cursor-pointer"
            >
              {jobPct !== null
                ? `Computing (${jobPct}%)`
                : profileName.trim()
                ? 'Design & Save Profile'
                : 'Preview Correction'}
            </button>
            {jobPct !== null && (
              <div className="space-y-1.5">
                <div className="h-1.5 w-full rounded-full bg-[#16181D] overflow-hidden border border-[#24272D]">
                  <div
                    className="h-full bg-[#D4A359] transition-all duration-200"
                    style={{ width: `${Math.max(4, Math.min(100, jobPct))}%` }}
                  />
                </div>
                <div className="flex items-center justify-between font-mono-tech text-[10px] text-[#E6BC78]">
                  <span className="truncate">{jobMsg}</span>
                  <span className="shrink-0 ml-2 text-[#8C8F96]">
                    {jobPct}%{jobElapsed != null ? ` · ${jobElapsed.toFixed(1)}s` : ''}
                  </span>
                </div>
              </div>
            )}
            {jobMsg && jobPct === null && (
              <div className="font-mono-tech text-[11px] text-[#E6BC78]">{jobMsg}</div>
            )}
            {lfNote && jobPct === null && (
              <div className="font-mono-tech text-[10px] text-[#8ECAE6]">{lfNote}</div>
            )}
          </div>

          <div className="lg:col-span-7 rounded-lg studio-panel p-5 space-y-3">
            <div className="flex items-center justify-between gap-2">
              <div className="text-[10px] font-semibold uppercase tracking-[0.18em] text-[#7C8089]">
                Predicted &amp; Verified Room Response
              </div>
              <span className="font-mono-tech text-[10px] text-[#D4A359]">
                Target: {target}
              </span>
            </div>
            <FreqChart
              height={340}
              emptyText="Select a target curve or run Preview Correction"
              series={(() => {
                const hasSub = Boolean(
                  mSetup?.speakers?.some((sp) => sp.role === 'sub') || verResult?.curve?.sum
                )
                const s: PlotSeries[] = designBA
                  ? [
                      {
                        label: hasSub ? 'Before (Mains)' : 'Before',
                        f: designBA.f,
                        db: designBA.before,
                        color: '#E06C65',
                        width: 1.4,
                      },
                      {
                        label: hasSub ? 'Predicted (Mains)' : 'Predicted',
                        f: designBA.f,
                        db: designBA.after,
                        color: '#7AA2D4',
                        width: 1.8,
                      },
                      {
                        label: `Target (${target})`,
                        f: targetCurve?.f || designBA.f,
                        db: targetCurve?.db || designBA.target,
                        color: '#D4A359',
                        width: 1.5,
                        dashed: true,
                      },
                    ]
                  : targetCurve
                  ? [
                      {
                        label: `Target (${targetCurve.name})`,
                        f: targetCurve.f,
                        db: targetCurve.db,
                        color: '#D4A359',
                        width: 1.8,
                        dashed: true,
                      },
                    ]
                  : []
                if (verResult?.curve?.sum) {
                  s.push({
                    label: 'Verified Full System (Mains + Sub)',
                    f: verResult.curve.f,
                    db: verResult.curve.sum,
                    color: '#4ADE80',
                    width: 2.5,
                  })
                  if (verResult.curve.achieved) {
                    s.push({
                      label: 'Verified Mains Only (>XO)',
                      f: verResult.curve.f,
                      db: verResult.curve.achieved,
                      color: '#A78BFA',
                      width: 1.3,
                      dashed: true,
                    })
                  }
                } else if (verResult?.curve?.achieved) {
                  s.push({
                    label: 'Verified (Measured)',
                    f: verResult.curve.f,
                    db: verResult.curve.achieved,
                    color: '#4ADE80',
                    width: 2.4,
                  })
                }
                return s
              })()}
            />

            {/* Closed-loop Verify & Refine bar */}
            <div className="border-t border-[#1E2025] pt-3 space-y-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="text-[10px] font-semibold uppercase tracking-[0.16em] text-[#7C8089]">
                    Closed-Loop Validation (Re-Measure Active Correction)
                  </div>
                  <div className="text-[11px] text-[#8C8F96]">
                    Sweeps each speaker + full acoustic sum through the running profile, then optionally refines the residual.
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <div className="inline-flex rounded-md bg-[#090A0C] border border-[#1E2025] p-0.5 text-[10px] font-mono-tech uppercase">
                    <button
                      onClick={() => setMicMode('browser')}
                      disabled={!browserMicSupported()}
                      className={`px-2 py-1 rounded cursor-pointer disabled:opacity-40 ${
                        micMode === 'browser'
                          ? 'bg-[#1D2026] text-[#E6BC78]'
                          : 'text-[#7C8089] hover:text-[#ECEAE4]'
                      }`}
                    >
                      Browser Mic
                    </button>
                    <button
                      onClick={() => setMicMode('engine')}
                      className={`px-2 py-1 rounded cursor-pointer ${
                        micMode === 'engine'
                          ? 'bg-[#1D2026] text-[#E6BC78]'
                          : 'text-[#7C8089] hover:text-[#ECEAE4]'
                      }`}
                    >
                      Engine Mic
                    </button>
                  </div>
                  <button
                    onClick={runAutoTune}
                    disabled={verPct !== null || refining || jobPct !== null}
                    className="px-3 py-1.5 rounded-md bg-[#4ADE80] hover:bg-[#6EE7A0] disabled:opacity-40 text-[#0C0D0F] text-[11px] font-semibold uppercase tracking-wider cursor-pointer"
                    title="Automatically verify, refine mains + sub bass balance, and re-verify until converged"
                  >
                    {verPct !== null ? `Auto-Tuning (${verPct}%)` : 'Auto-Tune'}
                  </button>
                  <button
                    onClick={runVerify}
                    disabled={verPct !== null || refining || jobPct !== null}
                    className="px-3 py-1.5 rounded-md border border-[#4ADE80]/50 bg-[#4ADE80]/10 hover:bg-[#4ADE80]/20 disabled:opacity-40 text-[#4ADE80] text-[11px] font-semibold uppercase tracking-wider cursor-pointer"
                  >
                    {verPct !== null ? `${verPct}%` : 'Verify Only'}
                  </button>
                  {verResult?.can_refine && (
                    <button
                      onClick={runRefine}
                      disabled={refining || verPct !== null}
                      className="px-3 py-1.5 rounded-md bg-[#D4A359] hover:bg-[#E6BC78] disabled:opacity-40 text-[#0C0D0F] text-[11px] font-semibold uppercase tracking-wider cursor-pointer"
                    >
                      {refining ? 'Refining...' : 'Refine from Verification'}
                    </button>
                  )}
                </div>
              </div>

              {verPct !== null && (
                <div className="h-1.5 w-full rounded-full bg-[#16181D] overflow-hidden border border-[#24272D]">
                  <div
                    className="h-full bg-[#4ADE80] transition-all duration-200"
                    style={{ width: `${Math.max(4, Math.min(100, verPct))}%` }}
                  />
                </div>
              )}

              {(verMsg || verResult) && (
                <div className="rounded-md studio-recessed p-2.5 space-y-2 font-mono-tech text-[11px]">
                  <div className="flex flex-wrap items-center gap-2">
                    {verResult?.dev_sum != null && (
                      <span className="px-2 py-0.5 rounded border border-[#4ADE80]/50 bg-[#4ADE80]/15 text-[#ECEAE4] font-semibold">
                        Full System RMS: {verResult.dev_sum.toFixed(2)} dB
                      </span>
                    )}
                    {verResult?.dev_target != null && (
                      <span className="px-2 py-0.5 rounded border border-[#A78BFA]/40 bg-[#A78BFA]/10 text-[#ECEAE4]">
                        Mains RMS: {verResult.dev_target.toFixed(2)} dB
                      </span>
                    )}
                    {verResult?.residual != null && (
                      <span className="px-2 py-0.5 rounded border border-[#7AA2D4]/40 bg-[#7AA2D4]/10 text-[#ECEAE4]">
                        Model residual: {verResult.residual.toFixed(2)} dB
                      </span>
                    )}
                    {verResult?.verdict && (
                      <span className="px-2 py-0.5 rounded border border-[#D4A359]/40 bg-[#D4A359]/10 text-[#E6BC78] uppercase text-[10px]">
                        {verResult.verdict}
                      </span>
                    )}
                  </div>
                  {verMsg && <div className="text-[#ECEAE4]">{verMsg}</div>}
                  {verResult && !verResult.can_refine && (
                    <div className="text-[#E5A93C] text-[10px]">
                      Generate/preview a profile in this session first to enable Refine from Verification.
                    </div>
                  )}
                  {refineSummary && (
                    <div className="border-t border-[#1E2025] pt-2.5 space-y-2">
                      <div className="flex flex-wrap items-center gap-2">
                        {refineSummary.saved ? (
                          <span className="px-2.5 py-1 rounded border border-[#4ADE80]/60 bg-[#4ADE80]/15 text-[#4ADE80] text-[11px] font-semibold">
                            {refineSummary.pushed ? 'Saved & Active: ' : 'Saved Profile: '}
                            &lsquo;{refineSummary.saved}&rsquo;
                          </span>
                        ) : (
                          <span className="px-2.5 py-1 rounded border border-[#E5A93C]/60 bg-[#E5A93C]/15 text-[#E5A93C] text-[11px] font-semibold">
                            Not Saved (Preview Only — enter a Profile Name to save)
                          </span>
                        )}
                        <span className="text-[10px] uppercase tracking-wider text-[#E6BC78]">
                          Pass {refineSummary.pass} · Max trim ±{refineSummary.maxTrimDb.toFixed(2)} dB
                        </span>
                      </div>
                      {refineSummary.changes.length > 0 && (
                        <div className="flex flex-wrap gap-1.5">
                          {refineSummary.changes.map((c) => (
                            <span
                              key={c.out}
                              className="px-1.5 py-0.5 rounded border border-[#24272D] bg-[#0F1114] text-[10px] text-[#ECEAE4]"
                            >
                              {c.name}: RMS {c.rms_db.toFixed(2)} dB (max ±{c.max_db.toFixed(1)})
                            </span>
                          ))}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>
        </div>
      )}

      {/* 2. Measurements & Diagnose */}
      {subTab === 'measure' && (
        <div className="space-y-4">
          {/* Live USB Mic Capture Wizard */}
          <div className="rounded-lg studio-panel p-5 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#1E2025] pb-3">
              <div>
                <div className="text-[10px] font-semibold uppercase tracking-[0.18em] text-[#D4A359]">
                  Live Room Capture · {mSetup?.host_label || state.host_label}
                </div>
                <div className="text-xs text-[#8C8F96] mt-0.5">
                  Plug your calibrated USB mic (e.g. UMIK-1) directly into the Pi and sweep from the browser.
                </div>
              </div>
              <div className="flex items-center gap-2">
                <div className="inline-flex rounded-md bg-[#090A0C] border border-[#1E2025] p-0.5 text-[10px] font-mono-tech uppercase">
                  <button
                    onClick={() => setMicMode('engine')}
                    className={`px-2 py-1 rounded cursor-pointer ${
                      micMode === 'engine'
                        ? 'bg-[#1D2026] text-[#E6BC78]'
                        : 'text-[#7C8089] hover:text-[#ECEAE4]'
                    }`}
                  >
                    Engine Mic
                  </button>
                  <button
                    onClick={() => {
                      setMicMode('browser')
                      loadBrowserMics()
                    }}
                    className={`px-2 py-1 rounded cursor-pointer ${
                      micMode === 'browser'
                        ? 'bg-[#1D2026] text-[#E6BC78]'
                        : 'text-[#7C8089] hover:text-[#ECEAE4]'
                    }`}
                  >
                    Browser Mic
                  </button>
                </div>
                <button
                  onClick={() => (micMode === 'browser' ? loadBrowserMics() : loadMeasureSetup())}
                  className="px-2.5 py-1 rounded text-[10px] font-mono-tech uppercase border border-[#24272D] bg-[#0F1114] hover:border-[#343841] text-[#8C8F96] hover:text-[#ECEAE4] cursor-pointer"
                >
                  Refresh Mics
                </button>
              </div>
            </div>

            <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
              {/* Left: Mic, Cal Upload, Sweep Controls */}
              <div className="lg:col-span-7 space-y-3">
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div>
                    <label className="block text-[10px] uppercase tracking-wider text-[#7C8089] mb-1">
                      {micMode === 'browser' ? 'Browser Microphone (This Device)' : 'Measurement Microphone'}
                    </label>
                    {micMode === 'browser' ? (
                      !browserMicSupported() ? (
                        <div className="rounded-md border border-[#D4A359]/40 bg-[#D4A359]/10 px-2.5 py-1.5 text-[11px] text-[#E6BC78] flex items-center justify-between gap-2">
                          <span>Requires HTTPS</span>
                          <a
                            href={`https://${window.location.hostname}${window.location.pathname}`}
                            className="underline font-semibold shrink-0"
                          >
                            Open HTTPS →
                          </a>
                        </div>
                      ) : (
                        <select
                          value={selBrowserMic}
                          onChange={(e) => setSelBrowserMic(e.target.value)}
                          className="w-full rounded-md border border-[#24272D] bg-[#090A0C] px-2.5 py-1.5 text-xs text-[#ECEAE4]"
                        >
                          {browserMics.map((m) => (
                            <option key={m.deviceId} value={m.deviceId}>
                              {m.isUmik ? `★ ${m.label}` : m.label}
                            </option>
                          ))}
                          {browserMics.length === 0 && (
                            <option value="">{browserMicErr || 'Click Refresh Mics'}</option>
                          )}
                        </select>
                      )
                    ) : (
                      <select
                        value={selMic}
                        onChange={(e) => setSelMic(e.target.value)}
                        className="w-full rounded-md border border-[#24272D] bg-[#090A0C] px-2.5 py-1.5 text-xs text-[#ECEAE4]"
                      >
                        {(mSetup?.mics || []).map((m) => (
                          <option key={m.name} value={m.name}>
                            {m.is_umik ? `★ ${m.name}` : m.name} ({m.in}ch)
                          </option>
                        ))}
                        {(mSetup?.mics || []).length === 0 && (
                          <option value="">No microphone detected</option>
                        )}
                      </select>
                    )}
                  </div>

                  <div>
                    <label className="block text-[10px] uppercase tracking-wider text-[#7C8089] mb-1">
                      Mic Calibration (.txt)
                    </label>
                    <div className="flex gap-1.5">
                      <select
                        value={selCal}
                        onChange={(e) => setSelCal(e.target.value)}
                        className="flex-1 min-w-0 rounded-md border border-[#24272D] bg-[#090A0C] px-2.5 py-1.5 text-xs text-[#ECEAE4]"
                      >
                        <option value="">(none)</option>
                        {(mSetup?.cal_files || []).map((c) => (
                          <option key={c} value={c}>
                            {c}
                          </option>
                        ))}
                      </select>
                      <label className="shrink-0 px-2.5 py-1.5 rounded-md border border-[#24272D] bg-[#0F1114] hover:border-[#D4A359]/60 text-[11px] text-[#D4A359] cursor-pointer">
                        Upload
                        <input
                          type="file"
                          accept=".txt,.cal,.frd"
                          className="hidden"
                          onChange={(e) => handleCalUpload(e.target.files?.[0])}
                        />
                      </label>
                    </div>
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-3 pt-1">
                  <div className="flex items-center gap-1.5">
                    <span className="text-[10px] uppercase tracking-wider text-[#7C8089]">Seats</span>
                    {([1, 3, 5] as const).map((n) => (
                      <button
                        key={n}
                        onClick={() => setTargetSeats(n)}
                        className={`px-2 py-0.5 rounded font-mono-tech text-[11px] border cursor-pointer ${
                          targetSeats === n
                            ? 'border-[#D4A359] bg-[#D4A359]/15 text-[#E6BC78]'
                            : 'border-[#24272D] bg-[#0F1114] text-[#8C8F96]'
                        }`}
                      >
                        {n}
                      </button>
                    ))}
                  </div>

                  <div className="flex items-center gap-1.5">
                    <span className="text-[10px] uppercase tracking-wider text-[#7C8089]">Sweep</span>
                    {[2, 4, 6].map((sec) => (
                      <button
                        key={sec}
                        onClick={() => setSweepDur(sec)}
                        className={`px-2 py-0.5 rounded font-mono-tech text-[11px] border cursor-pointer ${
                          sweepDur === sec
                            ? 'border-[#D4A359] bg-[#D4A359]/15 text-[#E6BC78]'
                            : 'border-[#24272D] bg-[#0F1114] text-[#8C8F96]'
                        }`}
                      >
                        {sec}s
                      </button>
                    ))}
                  </div>

                  <button
                    onClick={runLevelCheck}
                    disabled={!activeMic || capPct !== null || lvlPct !== null}
                    className="px-3.5 py-1.5 rounded-md border border-[#D4A359]/60 bg-[#D4A359]/10 hover:bg-[#D4A359]/20 disabled:opacity-40 text-[#E6BC78] text-xs font-semibold uppercase tracking-wider cursor-pointer"
                    title="Play pink-noise bursts across all speakers to verify mic and speaker levels"
                  >
                    {lvlPct !== null ? `Testing (${lvlPct}%)` : 'Level Check'}
                  </button>

                  <button
                    onClick={runCapturePosition}
                    disabled={!activeMic || capPct !== null || lvlPct !== null || lvlSweepDb === null}
                    title={
                      lvlSweepDb === null
                        ? 'Run Level Check first so the sweep plays at a safe calibrated volume'
                        : `Sweep at ${lvlSweepDb.toFixed(0)} dBFS`
                    }
                    className="px-4 py-1.5 rounded-md bg-[#D4A359] hover:bg-[#E6BC78] disabled:bg-[#1A1C21] disabled:text-[#585C64] text-[#0C0D0F] text-xs font-semibold uppercase tracking-wider cursor-pointer disabled:cursor-not-allowed"
                  >
                    {capPct !== null
                      ? `Sweeping (${capPct}%)`
                      : lvlSweepDb === null
                      ? 'Run Level Check First'
                      : `Capture Position ${(mSetup?.captured_positions || 0) + 1}`}
                  </button>

                  {(mSetup?.captured_positions || 0) > 0 && (
                    <button
                      onClick={async () => {
                        await api.clearCapture()
                        setLvlResults([])
                        setLvlSweepDb(null)
                        setCapMsg('Cleared session captures')
                        await loadMeasureSetup()
                      }}
                      className="px-2.5 py-1.5 rounded-md border border-[#24272D] bg-[#0F1114] text-[11px] text-[#8C8F96] hover:text-[#E06C65] cursor-pointer"
                    >
                      Clear
                    </button>
                  )}
                </div>

                {/* Level Check readout */}
                {lvlResults.length > 0 && (
                  <div className="rounded-md studio-recessed p-2.5 space-y-1.5">
                    <div className="flex items-center justify-between text-[10px] font-mono-tech uppercase tracking-wider text-[#7C8089]">
                      <span>Level Check Results (Trims Applied)</span>
                      {lvlSweepDb !== null && (
                        <span className="text-[#E6BC78]">Sweep: {lvlSweepDb.toFixed(0)} dBFS</span>
                      )}
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {lvlResults.map((ch) => {
                        const good = (ch.snr_db ?? 0) >= 12
                        return (
                          <div
                            key={ch.out}
                            className={`px-2 py-1 rounded border font-mono-tech text-[10px] ${
                              good
                                ? 'border-[#4ADE80]/40 bg-[#4ADE80]/10 text-[#ECEAE4]'
                                : 'border-[#E5A93C]/50 bg-[#E5A93C]/10 text-[#E5A93C]'
                            }`}
                          >
                            <span className="font-semibold">{ch.name}</span>{' '}
                            {ch.level_db != null ? `${ch.level_db} dB` : '--'}{' '}
                            {ch.trim_db != null && Math.abs(ch.trim_db) > 0.05 && (
                              <span className="text-[#E6BC78]">
                                ({ch.trim_db >= 0 ? '+' : ''}
                                {ch.trim_db} dB)
                              </span>
                            )}{' '}
                            <span className="text-[#8C8F96]">
                              SNR {ch.snr_db != null ? `${ch.snr_db}` : '--'}
                            </span>
                          </div>
                        )
                      })}
                    </div>
                  </div>
                )}

                {/* Always-visible New Capture Name + Optional Revision Link + Save */}
                <div className="space-y-2 pt-2 border-t border-[#1E2025]">
                  {state.measurements.length > 0 && (
                    <div className="flex flex-wrap items-center gap-2">
                      <select
                        value={saveParent}
                        onChange={(e) => setSaveParent(e.target.value)}
                        className="rounded-md border border-[#24272D] bg-[#090A0C] px-2.5 py-1.5 text-xs text-[#C8C6BE]"
                      >
                        <option value="">New measurement series</option>
                        {state.measurements.map((m) => (
                          <option key={`par_${m}`} value={m}>
                            New revision of: {m}
                          </option>
                        ))}
                      </select>
                      <input
                        placeholder="Note (e.g. Added back-wall panels)"
                        value={saveNote}
                        onChange={(e) => setSaveNote(e.target.value)}
                        className="flex-1 min-w-[160px] rounded-md border border-[#24272D] bg-[#090A0C] px-3 py-1.5 text-xs text-[#ECEAE4]"
                      />
                    </div>
                  )}
                  <div className="flex items-center gap-2">
                    <input
                      placeholder={
                        saveParent
                          ? `Optional name (auto: next revision of ${saveParent})`
                          : 'New capture name (e.g. Living Room 7.1)'
                      }
                      value={saveMeasName}
                      onChange={(e) => setSaveMeasName(e.target.value)}
                      className="flex-1 rounded-md border border-[#24272D] bg-[#090A0C] px-3 py-1.5 text-xs text-[#ECEAE4]"
                    />
                    <button
                      onClick={saveCapturedMeasurement}
                      disabled={(!saveMeasName.trim() && !saveParent) || (mSetup?.captured_positions || 0) === 0}
                      className="px-3.5 py-1.5 rounded-md bg-[#4ADE80] hover:bg-[#6EE7B7] disabled:bg-[#1A1C21] disabled:text-[#585C64] text-[#0C0D0F] text-xs font-semibold uppercase tracking-wider cursor-pointer"
                    >
                      Save ({mSetup?.captured_positions || 0} pos)
                    </button>
                  </div>
                </div>

                {capMsg && <div className="font-mono-tech text-[11px] text-[#E6BC78]">{capMsg}</div>}
              </div>

              {/* Right: Visual Seat Map */}
              <div className="lg:col-span-5 rounded-md studio-recessed p-3.5">
                <div className="flex items-center justify-between text-[10px] font-mono-tech text-[#666A73] mb-2">
                  <span>SPEAKERS ↑</span>
                  <span>
                    {mSetup?.captured_positions || 0} / {targetSeats} CAPTURED
                  </span>
                </div>
                <div className="relative h-28 flex items-center justify-center">
                  {(
                    [
                      { id: 1, x: '50%', y: '44%', lbl: '1' },
                      { id: 2, x: '24%', y: '34%', lbl: '2' },
                      { id: 3, x: '76%', y: '34%', lbl: '3' },
                      { id: 4, x: '34%', y: '76%', lbl: '4' },
                      { id: 5, x: '66%', y: '76%', lbl: '5' },
                    ] as const
                  )
                    .slice(0, targetSeats)
                    .map((pt) => {
                      const done = (mSetup?.captured_positions || 0) >= pt.id
                      const next = (mSetup?.captured_positions || 0) + 1 === pt.id
                      return (
                        <div
                          key={pt.id}
                          style={{ left: pt.x, top: pt.y }}
                          className={`absolute -translate-x-1/2 -translate-y-1/2 w-8 h-8 rounded-full border font-mono-tech text-xs flex items-center justify-center transition ${
                            done
                              ? 'border-[#4ADE80] bg-[#4ADE80]/20 text-[#4ADE80]'
                              : next
                              ? 'border-[#D4A359] bg-[#D4A359]/18 text-[#E6BC78] shadow-[0_0_12px_rgba(212,163,89,0.35)]'
                              : 'border-[#2A2D34] bg-[#131518] text-[#666A73]'
                          }`}
                        >
                          {pt.lbl}
                        </div>
                      )
                    })}
                </div>
                <div className="text-center text-[10px] text-[#666A73]">
                  Point mic at ceiling at seated ear height (~40 cm between seats)
                </div>
              </div>
            </div>
          </div>

          <div className="rounded-lg studio-panel p-4 flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-3">
              <span className="text-[10px] uppercase tracking-[0.16em] text-[#7C8089]">
                Saved Measurements
              </span>
              <select
                value={measName}
                onChange={(e) => setMeasName(e.target.value)}
                className="min-w-[220px] rounded-md border border-[#24272D] bg-[#090A0C] px-3 py-1.5 text-xs text-[#ECEAE4]"
              >
                {state.measurements.length === 0 ? (
                  <option value="">No saved measurements yet</option>
                ) : (
                  state.measurements.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))
                )}
              </select>
              {measName && (
                <button
                  onClick={async () => {
                    if (!window.confirm(`Delete saved measurement "${measName}"?`)) return
                    const res = await api.deleteMeasurement(measName)
                    setMeasDetail(null)
                    setMeasName(res.measurements[0] || '')
                    await onRefresh(false)
                  }}
                  title={`Delete "${measName}"`}
                  className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-md border border-[#24272D] bg-[#0F1114] hover:border-[#E06C65]/60 text-[11px] text-[#8C8F96] hover:text-[#E06C65] cursor-pointer"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                  Delete
                </button>
              )}
            </div>
            {measDetail && (
              <span className="font-mono-tech text-[11px] text-[#7C8089]">
                {measDetail.n_positions} POS · {measDetail.groups.length} CH ·{' '}
                {Math.round(measDetail.fs / 1000)} kHz
              </span>
            )}
          </div>

          <div className="rounded-lg studio-panel p-5 space-y-3">
            <div className="text-[10px] font-semibold uppercase tracking-[0.18em] text-[#7C8089]">
              Measured Room Response
            </div>
            <FreqChart
              height={300}
              emptyText={loadingMeas ? 'Loading measurement...' : 'Select a saved measurement'}
              series={
                measDetail
                  ? measDetail.curves.map((c, idx) => ({
                      label: c.label,
                      f: c.f,
                      db: c.db,
                      color: CHAN_COLORS[idx % CHAN_COLORS.length],
                      width: 1.6,
                    }))
                  : []
              }
            />
          </div>

          {measDetail && measDetail.findings.length > 0 && (
            <div className="space-y-3">
              <div className="flex items-center justify-between">
                <div className="text-[10px] font-semibold uppercase tracking-[0.18em] text-[#7C8089]">
                  Room Diagnosis · {measDetail.findings.length} Findings (click any item for details &amp; fix)
                </div>
                {measDetail.summary && (
                  <span className="text-[11px] text-[#8C8F96]">{measDetail.summary}</span>
                )}
              </div>

              <div className="space-y-2">
                {measDetail.findings.map((f, idx) => {
                  const open = expandedFinding === idx
                  const sevStyle =
                    f.severity === 'severe'
                      ? 'text-[#E06C65] border-[#E06C65]/40 bg-[#E06C65]/10'
                      : f.severity === 'moderate'
                      ? 'text-[#E5A93C] border-[#E5A93C]/40 bg-[#E5A93C]/10'
                      : f.severity === 'minor'
                      ? 'text-[#D4A359] border-[#D4A359]/35 bg-[#D4A359]/10'
                      : 'text-[#4ADE80] border-[#4ADE80]/30 bg-[#4ADE80]/10'
                  return (
                    <div
                      key={`${f.key}-${idx}`}
                      className={`rounded-lg studio-panel transition overflow-hidden ${
                        open ? 'border-[#D4A359]/60' : 'hover:border-[#32363E]'
                      }`}
                    >
                      <button
                        type="button"
                        onClick={() => setExpandedFinding(open ? null : idx)}
                        className="w-full px-4 py-3 flex items-center justify-between gap-3 text-left cursor-pointer"
                      >
                        <div className="flex items-center gap-2.5 min-w-0">
                          {open ? (
                            <ChevronDown className="w-3.5 h-3.5 text-[#D4A359] shrink-0" />
                          ) : (
                            <ChevronRight className="w-3.5 h-3.5 text-[#666A73] shrink-0" />
                          )}
                          <span className="text-xs font-medium text-[#ECEAE4] truncate">
                            {f.title}
                          </span>
                        </div>
                        <span
                          className={`shrink-0 font-mono-tech text-[9px] uppercase tracking-wider px-2 py-0.5 rounded border ${sevStyle}`}
                        >
                          {f.severity}
                        </span>
                      </button>

                      {open && (
                        <div className="px-4 pb-4 pt-2 border-t border-[#1E2025] space-y-3 bg-[#101215]">
                          {f.detail && (
                            <div>
                              <div className="text-[10px] font-semibold uppercase tracking-[0.16em] text-[#7C8089] mb-1">
                                What this means
                              </div>
                              <p className="text-xs text-[#C9C7C0] leading-relaxed">{f.detail}</p>
                            </div>
                          )}
                          {f.fix && (
                            <div className="rounded-md border border-[#D4A359]/30 bg-[#D4A359]/8 px-3.5 py-2.5">
                              <div className="text-[10px] font-semibold uppercase tracking-[0.16em] text-[#E6BC78] mb-1">
                                What you can do
                              </div>
                              <p className="text-xs text-[#ECEAE4] leading-relaxed">{f.fix}</p>
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  )
                })}
              </div>
            </div>
          )}
        </div>
      )}

      {/* 3. Profile Library */}
      {subTab === 'library' && (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
          <div className="lg:col-span-4 space-y-2">
            {state.profiles.map((p) => {
              const isSel = p.name === selProf
              const needsSync = state.is_remote && (p.sync === 'a' || p.sync === 'differ')
              return (
                <button
                  key={p.name}
                  onClick={() => setSelProf(p.name)}
                  className={`w-full rounded-lg border p-3.5 text-left transition cursor-pointer ${
                    isSel
                      ? 'border-[#D4A359]/80 bg-[#1B1915]'
                      : 'studio-panel hover:border-[#32363E]'
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-semibold text-[#ECEAE4] truncate">{p.name}</span>
                    <div className="flex items-center gap-1.5 shrink-0">
                      <span
                        className={`font-mono-tech text-[9px] px-1.5 py-0.5 rounded border ${
                          p.usage === 'music'
                            ? 'text-[#E6BC78] bg-[#D4A359]/10 border-[#D4A359]/30'
                            : 'text-[#8ECAE6] bg-[#8ECAE6]/10 border-[#8ECAE6]/30'
                        }`}
                      >
                        {p.usage_label || (p.usage === 'music' ? 'Music' : 'Movies & Music')}
                      </span>
                      {p.lf_modes && (
                        <span className="font-mono-tech text-[9px] px-1.5 py-0.5 rounded border text-[#4ADE80] bg-[#4ADE80]/10 border-[#4ADE80]/30">
                          LF NULL
                        </span>
                      )}
                      {p.name === state.transport.profile && (
                        <span className="w-2 h-2 rounded-full bg-[#4ADE80] shadow-[0_0_6px_#4ADE80]" />
                      )}
                    </div>
                  </div>
                  <div className="font-mono-tech text-[10px] text-[#7C8089] mt-1">
                    {p.target} · {p.latency}
                    {p.stale ? ' · OLDER ALGO' : needsSync ? ' · UNSYNCED' : ''}
                    {p.newer_measurement ? ` · NEWER MEAS (${p.newer_measurement})` : ''}
                  </div>
                </button>
              )
            })}
          </div>

          <div className="lg:col-span-8 rounded-lg studio-panel p-5 space-y-4">
            {activeLibProf ? (
              <>
                {activeLibProf.newer_measurement && (
                  <div className="rounded-md border border-[#4ADE80]/35 bg-[#4ADE80]/10 px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2 text-xs">
                    <span className="text-[#ECEAE4]">
                      Newer measurement revision{' '}
                      <span className="font-mono-tech text-[#4ADE80] font-semibold">
                        {activeLibProf.newer_measurement}
                      </span>{' '}
                      is available (this profile was built from <span className="font-mono-tech">{activeLibProf.source}</span>).
                    </span>
                    <button
                      onClick={() => {
                        setMeasName(activeLibProf.newer_measurement!)
                        setProfileName(activeLibProf.name)
                        setSubTab('design')
                      }}
                      className="px-3 py-1 rounded bg-[#4ADE80] hover:bg-[#6EE7B7] text-[#0C0D0F] text-[11px] font-semibold cursor-pointer"
                    >
                      Redesign from {activeLibProf.newer_measurement}
                    </button>
                  </div>
                )}
                <div className="flex flex-wrap items-start justify-between gap-3 border-b border-[#1E2025] pb-3.5">
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <h2 className="text-base font-semibold text-[#ECEAE4]">{activeLibProf.name}</h2>
                      <span
                        className={`font-mono-tech text-[10px] px-2 py-0.5 rounded border ${
                          activeLibProf.usage === 'music'
                            ? 'text-[#E6BC78] bg-[#D4A359]/10 border-[#D4A359]/30'
                            : 'text-[#8ECAE6] bg-[#8ECAE6]/10 border-[#8ECAE6]/30'
                        }`}
                      >
                        {activeLibProf.usage_label ||
                          (activeLibProf.usage === 'music' ? 'Music' : 'Movies & Music')}
                      </span>
                    </div>
                    <div className="font-mono-tech text-[11px] text-[#7C8089] mt-0.5">
                      {activeLibProf.target} · {activeLibProf.latency} ·{' '}
                      {Math.round(activeLibProf.fs / 1000)} kHz
                      {activeLibProf.source ? ` · ${activeLibProf.source}` : ''}
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    {state.is_remote && (
                      <button
                        onClick={async () => {
                          await api.pushProfile(activeLibProf.name, true)
                          await onRefresh(true)
                        }}
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-[#D4A359] hover:bg-[#E6BC78] text-[#0C0D0F] text-[11px] font-semibold uppercase tracking-wider cursor-pointer"
                      >
                        <Upload className="w-3 h-3" /> Send &amp; Play
                      </button>
                    )}
                    <button
                      onClick={async () => {
                        await api.deleteProfile(activeLibProf.name, false)
                        await onRefresh(true)
                      }}
                      className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-md border border-[#262930] bg-[#0F1114] hover:border-[#E06C65]/60 text-[11px] text-[#7C8089] hover:text-[#E06C65] cursor-pointer"
                    >
                      <Trash2 className="w-3 h-3" /> Delete
                    </button>
                  </div>
                </div>

                {profCurves?.before_after && (
                  <div>
                    <div className="flex items-center justify-between text-[10px] font-semibold uppercase tracking-[0.16em] text-[#7C8089] mb-2">
                      <span>Room Response (Before / Predicted / Target)</span>
                      {profCurves.meta?.refine_passes ? (
                        <span className="font-mono-tech text-[#4ADE80]">
                          Refined ({profCurves.meta.refine_passes} pass{profCurves.meta.refine_passes > 1 ? 'es' : ''})
                        </span>
                      ) : null}
                    </div>
                    <FreqChart
                      height={250}
                      series={
                        [
                          profCurves.before_after.before && {
                            label: 'Before',
                            ...profCurves.before_after.before,
                            color: '#E06C65',
                            width: 1.5,
                          },
                          profCurves.before_after.after && {
                            label: 'Predicted',
                            ...profCurves.before_after.after,
                            color: '#7AA2D4',
                            width: 2.0,
                          },
                          profCurves.before_after.target && {
                            label: 'Target',
                            ...profCurves.before_after.target,
                            color: '#D4A359',
                            width: 1.3,
                            dashed: true,
                          },
                          profCurves.verified?.curve?.sum && {
                            label: 'Verified Full System',
                            f: profCurves.verified.curve.f,
                            db: profCurves.verified.curve.sum,
                            color: '#4ADE80',
                            width: 2.3,
                          },
                        ].filter(Boolean) as PlotSeries[]
                      }
                    />
                  </div>
                )}

                {profCurves?.per_channel_filters && profCurves.per_channel_filters.length > 0 ? (
                  <div className="space-y-2.5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="text-[10px] font-semibold uppercase tracking-[0.16em] text-[#7C8089]">
                        Per-Channel Correction Filters (Parallel Bank + CAP Modes)
                      </div>
                      <div className="flex flex-wrap items-center gap-1">
                        <button
                          onClick={() => setLibChanFilter('all')}
                          className={`px-2 py-0.5 rounded font-mono-tech text-[10px] border cursor-pointer ${
                            libChanFilter === 'all'
                              ? 'border-[#D4A359] bg-[#D4A359]/15 text-[#E6BC78]'
                              : 'border-[#24272D] bg-[#0F1114] text-[#8C8F96] hover:text-[#ECEAE4]'
                          }`}
                        >
                          All ({profCurves.per_channel_filters.length})
                        </button>
                        {profCurves.per_channel_filters.map((ch, idx) => {
                          const active = libChanFilter === ch.out
                          const col = CHAN_COLORS[idx % CHAN_COLORS.length]
                          return (
                            <button
                              key={ch.out}
                              onClick={() => setLibChanFilter(active ? 'all' : ch.out)}
                              className={`inline-flex items-center gap-1 px-2 py-0.5 rounded font-mono-tech text-[10px] border cursor-pointer ${
                                active
                                  ? 'border-[#D4A359] bg-[#D4A359]/15 text-[#ECEAE4]'
                                  : 'border-[#24272D] bg-[#0F1114] text-[#8C8F96] hover:text-[#ECEAE4]'
                              }`}
                            >
                              <span className="w-1.5 h-1.5 rounded-full" style={{ backgroundColor: col }} />
                              {ch.name}
                            </button>
                          )
                        })}
                      </div>
                    </div>
                    <FreqChart
                      height={230}
                      ymin={-20}
                      ymax={10}
                      series={profCurves.per_channel_filters
                        .filter((ch) => libChanFilter === 'all' || libChanFilter === ch.out)
                        .map((ch) => {
                          const idx = profCurves.per_channel_filters!.findIndex((x) => x.out === ch.out)
                          return {
                            label: `${ch.name}${ch.cap_count ? ` (+${ch.cap_count} CAP)` : ''}`,
                            f: ch.f,
                            db: ch.db,
                            color: CHAN_COLORS[idx % CHAN_COLORS.length],
                            width: libChanFilter === ch.out ? 2.4 : 1.5,
                          }
                        })}
                    />
                    <div className="flex flex-wrap gap-1.5 pt-1">
                      {profCurves.per_channel_filters.map((ch, idx) => (
                        <div
                          key={ch.out}
                          className="px-2 py-1 rounded border border-[#24272D] bg-[#0F1114] font-mono-tech text-[10px] text-[#C9C7C0]"
                        >
                          <span
                            className="inline-block w-1.5 h-1.5 rounded-full mr-1.5"
                            style={{ backgroundColor: CHAN_COLORS[idx % CHAN_COLORS.length] }}
                          />
                          <span className="font-semibold text-[#ECEAE4]">{ch.name}</span>{' '}
                          <span className="text-[#8C8F96]">{ch.delay_ms.toFixed(1)} ms</span>
                          {ch.cap_count > 0 && (
                            <span className="text-[#D4A359] ml-1">· {ch.cap_count} CAP</span>
                          )}
                        </div>
                      ))}
                    </div>
                  </div>
                ) : profCurves?.fir_curve ? (
                  <div>
                    <div className="text-[10px] font-semibold uppercase tracking-[0.16em] text-[#7C8089] mb-2">
                      Filter Response (Channel-Averaged)
                    </div>
                    <FreqChart
                      height={180}
                      ymin={-16}
                      ymax={10}
                      series={[
                        {
                          label: 'Correction',
                          ...profCurves.fir_curve,
                          color: '#D4A359',
                          width: 1.8,
                        },
                      ]}
                    />
                  </div>
                ) : null}
              </>
            ) : (
              <div className="text-xs text-[#7C8089]">Select a profile to inspect.</div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
