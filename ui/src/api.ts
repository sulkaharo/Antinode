import type {
  AppState,
  HardwareConfig,
  LiveTelemetry,
  MeasurementDetail,
  RoomAnalysisResponse,
  RoomModel,
  RoutingPayload,
} from './types'

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json' },
    ...init,
  })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) {
    throw new Error(data.error || `HTTP ${res.status}`)
  }
  return data as T
}

export const api = {
  getState: (refresh = false) =>
    req<AppState>(`/api/app/state${refresh ? '?refresh=1' : ''}`),

  setHost: (host: string) =>
    req<AppState>('/api/app/host', {
      method: 'POST',
      body: JSON.stringify({ host }),
    }),

  discoverHosts: () =>
    req<{ agents: Array<{ host?: string; address?: string; name?: string; ip?: string }> }>(
      '/api/app/discover'
    ),

  setPlaybackMode: (mode: 'corrected' | 'passthrough' | 'stop', profile?: string) =>
    req<{ ok: boolean; error: string }>('/api/app/playback/mode', {
      method: 'POST',
      body: JSON.stringify({ mode, profile }),
    }),

  setVolume: (volume_db: number) =>
    req<{ ok: boolean; error: string }>('/api/app/playback/volume', {
      method: 'POST',
      body: JSON.stringify({ volume_db }),
    }),

  setSurroundSteer: (enabled: boolean) =>
    req<{ ok: boolean; surround_steer?: boolean; error: string }>('/api/app/playback/steer', {
      method: 'POST',
      body: JSON.stringify({ enabled }),
    }),

  setLoudness: (enabled: boolean, ref_db: number, profile?: string) =>
    req<{ ok: boolean; loudness: boolean; loudness_ref: number; error: string }>(
      '/api/app/playback/loudness',
      {
        method: 'POST',
        body: JSON.stringify({ enabled, ref_db, profile: profile || '' }),
      }
    ),

  getBluetooth: () => req<import('./types').BluetoothState>('/api/app/bluetooth'),

  setBluetoothDiscoverable: (on: boolean) =>
    req<import('./types').BluetoothState & { ok: boolean }>('/api/app/bluetooth/discoverable', {
      method: 'POST',
      body: JSON.stringify({ on }),
    }),

  forgetBluetooth: (mac: string) =>
    req<import('./types').BluetoothState & { ok: boolean }>('/api/app/bluetooth/forget', {
      method: 'POST',
      body: JSON.stringify({ mac }),
    }),

  getLive: () => req<LiveTelemetry>('/api/app/live'),

  getRouting: () => req<RoutingPayload>('/api/app/routing'),

  saveRouting: (config: HardwareConfig) =>
    req<{ ok: boolean; error?: string; problems: string[]; warnings: string[]; config?: HardwareConfig }>(
      '/api/app/routing',
      { method: 'POST', body: JSON.stringify({ config }) }
    ),

  applyRoutingPreset: (payload: Record<string, any>) =>
    req<{ config: HardwareConfig; problems: string[]; warnings: string[]; why_not_configured: string }>(
      '/api/app/routing/preset',
      { method: 'POST', body: JSON.stringify(payload) }
    ),

  testTone: (out: number, device?: string, device_channel?: number) =>
    req<{ ok: boolean; error: string }>('/api/app/routing/test', {
      method: 'POST',
      body: JSON.stringify({ out, device, device_channel }),
    }),

  getProfileCurves: (name: string) =>
    req<{
      name: string
      meta: Record<string, any>
      before_after: { before?: { f: number[]; db: number[] }; after?: { f: number[]; db: number[] }; target?: { f: number[]; db: number[] } } | null
      fir_curve: { f: number[]; db: number[] } | null
      per_channel_filters?: Array<{
        out: number
        name: string
        f: number[]
        db: number[]
        delay_ms: number
        cap_count: number
      }>
      verified?: {
        dev_sum?: number | null
        dev_target?: number | null
        curve?: { f: number[]; achieved?: number[] | null; sum?: number[] | null } | null
      } | null
    }>(`/api/app/profiles/${encodeURIComponent(name)}/curves`),

  pushProfile: (name: string, play = true) =>
    req<{ ok: boolean; error: string; profiles: AppState['profiles'] }>('/api/app/profiles/push', {
      method: 'POST',
      body: JSON.stringify({ name, play }),
    }),

  deleteProfile: (name: string, on_remote = false) =>
    req<{ ok: boolean; profiles: AppState['profiles'] }>('/api/app/profiles/delete', {
      method: 'POST',
      body: JSON.stringify({ name, on_remote }),
    }),

  getTargetCurve: (name: string) =>
    req<{ name: string; description: string; f: number[]; db: number[] }>(
      `/api/app/target?name=${encodeURIComponent(name)}`
    ),

  getMeasurement: (name: string) =>
    req<MeasurementDetail>(`/api/app/measurements/${encodeURIComponent(name)}`),

  deleteMeasurement: (name: string) =>
    req<{ ok: boolean; measurements: string[] }>('/api/app/measurements/delete', {
      method: 'POST',
      body: JSON.stringify({ name }),
    }),

  getMeasureSetup: () =>
    req<{
      host_label: string
      mics: Array<{ name: string; in: number; is_umik: boolean }>
      speakers: Array<{ out: number; name: string; role: string }>
      cal_files: string[]
      captured_positions: number
      capture_groups: string[]
      excitation_dbfs: number | null
    }>('/api/app/measure/setup'),

  uploadCal: (filename: string, content: string) =>
    req<{ ok: boolean; filename?: string; error?: string }>('/api/app/measure/cal', {
      method: 'POST',
      body: JSON.stringify({ filename, content }),
    }),

  startLevelCheck: (in_device: string) =>
    req<{ job_id: string }>('/api/app/measure/level_check', {
      method: 'POST',
      body: JSON.stringify({ in_device }),
    }),
  startCapture: (body: { in_device: string; duration: number; cal_file: string }) =>
    req<{ job_id: string }>('/api/app/measure/capture', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  browserLevelStart: (body: { seconds?: number; dbfs?: number }) =>
    req<{ ok: boolean; fs?: number; dbfs?: number; record_s?: number; n_channels?: number; error?: string }>(
      '/api/app/measure/browser_level_start',
      { method: 'POST', body: JSON.stringify(body) }
    ),
  browserLevelUpload: (body: { pcm_b64: string; sample_rate: number }) =>
    req<{
      ok: boolean
      retry_dbfs?: number
      weak?: string[]
      excitation_dbfs?: number | null
      applied?: boolean
      apply_error?: string
      channels?: Array<{
        out: number
        name: string
        level_db: number | null
        snr_db: number | null
        trim_db: number | null
      }>
      error?: string
    }>('/api/app/measure/browser_level_upload', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  browserCaptureStart: (body: { duration: number; cal_file: string }) =>
    req<{ ok: boolean; fs?: number; duration_s?: number; record_s?: number; n_channels?: number; error?: string }>(
      '/api/app/measure/browser_start',
      { method: 'POST', body: JSON.stringify(body) }
    ),
  browserCaptureUpload: (body: { pcm_b64: string; sample_rate: number }) =>
    req<{ ok: boolean; captured_positions?: number; error?: string }>(
      '/api/app/measure/browser_upload',
      { method: 'POST', body: JSON.stringify(body) }
    ),

  saveMeasurement: (name: string, opts?: { parent?: string; note?: string }) =>
    req<{ ok: boolean; name?: string; measurements?: string[]; error?: string }>(
      '/api/app/measure/save',
      { method: 'POST', body: JSON.stringify({ name, parent: opts?.parent || '', note: opts?.note || '' }) }
    ),

  clearCapture: () =>
    req<{ ok: boolean; captured_positions: number }>('/api/app/measure/clear', {
      method: 'POST',
      body: JSON.stringify({}),
    }),

  startVerify: (body: { in_device: string; duration?: number; cal_file?: string; target?: string }) =>
    req<{ job_id: string }>('/api/app/verify/start', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  browserVerifyStart: (body: { duration?: number; cal_file?: string; target?: string }) =>
    req<{ ok: boolean; fs?: number; duration_s?: number; record_s?: number; n_channels?: number; error?: string }>(
      '/api/app/verify/browser_start',
      { method: 'POST', body: JSON.stringify(body) }
    ),

  browserVerifyUpload: (body: { pcm_b64: string; sample_rate: number }) =>
    req<VerifyOutcome>('/api/app/verify/browser_upload', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  refineFromVerify: (body: { save_name?: string; target?: string; damping?: number }) =>
    req<{
      ok: boolean
      saved?: string
      pushed?: boolean
      push_error?: string
      refine_passes?: number
      max_trim_db?: number
      changes?: Array<{ out: number; name: string; rms_db: number; max_db: number }>
      before_after?: { f: number[]; before: number[]; after: number[]; target: number[] } | null
      error?: string
    }>('/api/app/verify/refine', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  startDesign: (body: Record<string, any>) =>
    req<{ job_id: string }>('/api/app/design', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  getJob: (id: string) =>
    req<{
      id: string
      status: 'running' | 'done' | 'error'
      progress: number
      stage?: string
      elapsed_s?: number
      message: string
      error: string
      result: any
    }>(`/api/app/jobs/${encodeURIComponent(id)}`),

  getRoom: (opts?: { profile?: string; measurement?: string; compare?: string }) => {
    const params = new URLSearchParams()
    if (opts?.profile) params.set('profile', opts.profile)
    if (opts?.measurement) params.set('measurement', opts.measurement)
    if (opts?.compare) params.set('compare', opts.compare)
    const qs = params.toString()
    return req<RoomAnalysisResponse>(`/api/app/room${qs ? `?${qs}` : ''}`)
  },

  updateRoom: (body: { room: RoomModel; profile?: string; measurement?: string; compare?: string; save?: boolean }) =>
    req<RoomAnalysisResponse>('/api/app/room', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
}

export interface VerifyOutcome {
  ok: boolean
  dev_target?: number | null
  dev_sum?: number | null
  sub_band_err_db?: number | null
  residual?: number | null
  verdict?: 'verified' | 'improved' | 'converged' | 'regressed'
  reverted?: boolean
  can_refine?: boolean
  refine_passes?: number
  curve?: { f: number[]; achieved: number[] | null; sum: number[] | null } | null
  error?: string
}
