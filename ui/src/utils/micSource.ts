import { api, VerifyOutcome } from '../api'
import { browserMicSupported, float32ToBase64, recordBrowserMic } from './browserMic'

export type MicSource =
  | { kind: 'engine'; id: string }
  | { kind: 'browser'; id: string }

export interface LevelCheckChannel {
  out: number
  name: string
  level_db: number | null
  snr_db: number | null
  trim_db: number | null
}

async function pollJob(
  jobId: string,
  onProgress: (pct: number, msg: string) => void
): Promise<any> {
  return new Promise((resolve, reject) => {
    const id = window.setInterval(async () => {
      try {
        const j = await api.getJob(jobId)
        onProgress(Math.round((j.progress || 0) * 100), j.message)
        if (j.status === 'done') {
          window.clearInterval(id)
          resolve(j.result)
        } else if (j.status === 'error') {
          window.clearInterval(id)
          reject(new Error(j.error || j.message || 'Job failed'))
        }
      } catch (e) {
        window.clearInterval(id)
        reject(e)
      }
    }, 300)
  })
}

export interface LevelCheckOutcome {
  channels: LevelCheckChannel[]
  excitationDbfs: number | null
  applied: boolean
}

/** Run a pink-noise Level Check (with SNR ladder + trim apply) using Engine Mic or Browser Mic. */
export async function runLevelCheckWithMic(
  mic: MicSource,
  nSpeakers: number,
  onProgress: (pct: number, msg: string) => void
): Promise<LevelCheckOutcome> {
  if (mic.kind === 'engine') {
    onProgress(0, 'Preparing pink-noise level check...')
    const { job_id } = await api.startLevelCheck(mic.id)
    const res = await pollJob(job_id, onProgress)
    return {
      channels: res?.channels || [],
      excitationDbfs: res?.excitation_dbfs ?? null,
      applied: Boolean(res?.applied),
    }
  }

  if (!browserMicSupported()) {
    throw new Error('Open https://antinode.local to use a browser microphone.')
  }

  let dbfs: number | undefined = undefined
  for (let attempt = 0; attempt < 5; attempt++) {
    onProgress(
      attempt * 15,
      attempt === 0
        ? 'Preparing Pi for browser-mic level check...'
        : `Stepping probe up to ${dbfs} dBFS...`
    )
    const estS = Math.max(1, nSpeakers) * 1.7 + 3.5
    let recordS = estS
    const { pcm, sampleRate } = await recordBrowserMic(
      mic.id,
      recordS,
      async () => {
        const started = await api.browserLevelStart({ seconds: 1.2, ...(dbfs !== undefined ? { dbfs } : {}) })
        if (!started.ok) throw new Error(started.error || 'Could not start level check on Pi')
        if (started.record_s) recordS = started.record_s
        onProgress(
          10,
          `Playing pink noise at ${started.dbfs ?? -40} dBFS across ${started.n_channels || nSpeakers} speakers...`
        )
      },
      (frac) => onProgress(Math.round(frac * 90), 'Recording pink noise in browser...')
    )
    onProgress(95, 'Analysing speaker levels & trims...')
    const up = await api.browserLevelUpload({
      pcm_b64: float32ToBase64(pcm),
      sample_rate: sampleRate,
    })
    if (!up.ok) throw new Error(up.error || 'Level check analysis failed')
    if (up.retry_dbfs !== undefined) {
      dbfs = up.retry_dbfs
      continue
    }
    return {
      channels: up.channels || [],
      excitationDbfs: up.excitation_dbfs ?? null,
      applied: Boolean(up.applied),
    }
  }
  throw new Error('Level check did not converge within 5 passes')
}

/** Run a staggered multi-channel room sweep using either an Engine Mic or a Browser Mic. */
export async function runCaptureWithMic(
  mic: MicSource,
  opts: { duration: number; calFile: string; nSpeakers: number },
  onProgress: (pct: number, msg: string) => void
): Promise<{ capturedPositions: number }> {
  if (mic.kind === 'engine') {
    onProgress(0, 'Starting sweep...')
    const { job_id } = await api.startCapture({
      in_device: mic.id,
      duration: opts.duration,
      cal_file: opts.calFile,
    })
    const res = await pollJob(job_id, onProgress)
    return { capturedPositions: Number(res?.captured_positions || 0) }
  }

  if (!browserMicSupported()) {
    throw new Error('Open https://antinode.local to use a browser microphone.')
  }
  onProgress(0, 'Preparing Pi for browser-mic sweep...')
  const estS = Math.max(1, opts.nSpeakers) * (opts.duration + 1.5) + 4.5
  let recordS = estS
  const { pcm, sampleRate } = await recordBrowserMic(
    mic.id,
    recordS,
    async () => {
      const started = await api.browserCaptureStart({
        duration: opts.duration,
        cal_file: opts.calFile,
      })
      if (!started.ok) throw new Error(started.error || 'Could not start sweep on Pi')
      if (started.record_s) recordS = started.record_s
      onProgress(5, `Sweeping ${started.n_channels || opts.nSpeakers} ch (recording in browser)...`)
    },
    (frac) => onProgress(Math.round(frac * 92), 'Recording sweep in browser...')
  )
  onProgress(95, 'Uploading & deconvolving browser recording...')
  const up = await api.browserCaptureUpload({
    pcm_b64: float32ToBase64(pcm),
    sample_rate: sampleRate,
  })
  if (!up.ok) throw new Error(up.error || 'Upload/deconvolution failed')
  return { capturedPositions: Number(up.captured_positions || 0) }
}

/**
 * Run a corrected Verification sweep (per speaker + full-system acoustic sum)
 * using either an Engine Mic or a Browser Mic.
 */
export async function runVerifyWithMic(
  mic: MicSource,
  opts: { duration: number; calFile: string; target: string; nSpeakers: number },
  onProgress: (pct: number, msg: string) => void
): Promise<VerifyOutcome> {
  if (mic.kind === 'engine') {
    onProgress(5, 'Starting verification sweep...')
    const { job_id } = await api.startVerify({
      in_device: mic.id,
      duration: opts.duration,
      cal_file: opts.calFile,
      target: opts.target,
    })
    const j = await pollJob(job_id, onProgress)
    if (j.status === 'error') throw new Error(j.error || j.message || 'Verification failed')
    return (j.result || { ok: true }) as VerifyOutcome
  }

  if (!browserMicSupported()) {
    throw new Error('Open https://antinode.local to use a browser microphone.')
  }
  onProgress(0, 'Preparing Pi for corrected verification sweep...')
  const estS = (Math.max(1, opts.nSpeakers) + 1) * (opts.duration + 1.5) + 4.5
  let recordS = estS
  const { pcm, sampleRate } = await recordBrowserMic(
    mic.id,
    recordS,
    async () => {
      const started = await api.browserVerifyStart({
        duration: opts.duration,
        cal_file: opts.calFile,
        target: opts.target,
      })
      if (!started.ok) throw new Error(started.error || 'Could not start verification sweep')
      if (started.record_s) recordS = started.record_s
      onProgress(5, `Verifying ${started.n_channels || opts.nSpeakers + 1} groups (recording in browser)...`)
    },
    (frac) => onProgress(Math.round(frac * 92), 'Recording corrected verification sweep...')
  )
  onProgress(95, 'Scoring verified room response...')
  const up = await api.browserVerifyUpload({
    pcm_b64: float32ToBase64(pcm),
    sample_rate: sampleRate,
  })
  if (!up.ok) throw new Error(up.error || 'Verification scoring failed')
  return up
}

export interface AutoTuneSummary {
  passes: number
  initialScore: number | null
  finalScore: number | null
  stoppedReason: string
  reverted: boolean
  lastVerify: VerifyOutcome
  lastBeforeAfter: { f: number[]; before: number[]; after: number[]; target: number[] } | null
  lastRefine: {
    pass: number
    saved: string
    pushed: boolean
    maxTrimDb: number
    changes: Array<{ out: number; name: string; rms_db: number; max_db: number }>
  } | null
}

/**
 * Closed-loop Auto-Tune: Verify -> Refine (mains + sub-to-mains bass balance) -> Re-Verify
 * up to `maxPasses`, stopping automatically on convergence or reverting on regression.
 */
export async function runAutoTuneWithMic(
  mic: MicSource,
  opts: {
    duration: number
    calFile: string
    target: string
    saveName?: string
    nSpeakers: number
    maxPasses?: number
  },
  onProgress: (pct: number, msg: string) => void,
  onVerifyUpdate?: (v: VerifyOutcome) => void
): Promise<AutoTuneSummary> {
  const maxPasses = Math.max(1, Math.min(3, opts.maxPasses ?? 3))
  let initialScore: number | null = null
  let bestScore: number | null = null
  let lastVerify: VerifyOutcome | null = null
  let lastBA: AutoTuneSummary['lastBeforeAfter'] = null
  let lastRefine: AutoTuneSummary['lastRefine'] = null
  let stoppedReason = ''
  let reverted = false

  for (let pass = 1; pass <= maxPasses; pass++) {
    const basePct = Math.round(((pass - 1) / maxPasses) * 100)
    const spanPct = Math.round(100 / maxPasses)
    const v = await runVerifyWithMic(
      mic,
      { duration: opts.duration, calFile: opts.calFile, target: opts.target, nSpeakers: opts.nSpeakers },
      (p, m) => onProgress(basePct + Math.round((p / 100) * spanPct * 0.8), `Pass ${pass}/${maxPasses}: ${m}`)
    )
    lastVerify = v
    if (onVerifyUpdate) onVerifyUpdate(v)
    const score = v.dev_sum ?? v.dev_target ?? null
    if (initialScore === null) initialScore = score
    if (score !== null && (bestScore === null || score < bestScore)) bestScore = score

    if (v.reverted || v.verdict === 'regressed') {
      reverted = true
      stoppedReason = `Pass ${pass} regressed — kept best pass (${bestScore?.toFixed(2) ?? '--'} dB RMS).`
      break
    }
    if (pass > 1 && v.verdict === 'converged') {
      stoppedReason = `Converged after ${pass - 1} refinement pass(es) (${score?.toFixed(2) ?? '--'} dB RMS).`
      break
    }
    if (!v.can_refine) {
      stoppedReason = 'Verified (generate a profile in this session to enable automatic refinement).'
      break
    }
    if (pass === maxPasses) {
      stoppedReason = `Completed ${maxPasses} passes (${bestScore?.toFixed(2) ?? '--'} dB RMS).`
      break
    }

    onProgress(basePct + Math.round(spanPct * 0.88), `Pass ${pass}/${maxPasses}: Refining filters & sub balance...`)
    const ref = await api.refineFromVerify({
      save_name: opts.saveName || undefined,
      target: opts.target,
    })
    if (!ref.ok) throw new Error(ref.error || 'Auto-refine failed')
    if (ref.before_after) lastBA = ref.before_after
    lastRefine = {
      pass: ref.refine_passes || pass,
      saved: ref.saved || '',
      pushed: Boolean(ref.pushed),
      maxTrimDb: ref.max_trim_db ?? 0,
      changes: ref.changes || [],
    }
  }

  onProgress(100, stoppedReason || 'Auto-Tune complete')
  return {
    passes: lastRefine?.pass || 0,
    initialScore,
    finalScore: bestScore,
    stoppedReason: stoppedReason || 'Auto-Tune complete',
    reverted,
    lastVerify: lastVerify!,
    lastBeforeAfter: lastBA,
    lastRefine,
  }
}
