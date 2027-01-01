export interface Send {
  input: number
  gain_db: number
  invert?: boolean
}

export interface Crossover {
  freq: number
  order: number
}

export interface Strip {
  out: number
  name: string
  role: string
  sends: Send[]
  device?: string
  device_channel?: number
  gain_db: number
  delay_ms: number
  invert?: boolean
  lowpass?: Crossover | null
  highpass?: Crossover | null
}

export interface HardwareConfig {
  inputs: number
  outputs: number
  fs?: number
  capture_device: string
  capture_source?: string
  playback_device: string
  input_format?: string
  input_labels?: Record<string, string>
  device_use?: Record<string, boolean>
  strips: Strip[]
}

export interface TransportState {
  running: boolean
  mode: string
  profile: string
  volume_db: number
  headroom_db: number
  clipped: number
  error: string
  programme: {
    playing?: string
    full?: string
    name?: string
    narrowed?: boolean
    speakers?: number
    inputs?: string[]
  }
  capture_rms: number[]
  playback_peak: number[]
}

export interface ProfileSummary {
  name: string
  target: string
  realization: string
  usage?: 'movies_music' | 'music'
  usage_label?: string
  lf_modes?: boolean
  loudness?: boolean
  loudness_ref?: number
  latency: string
  fs: number
  channels: number
  created: string
  source: string
  stale: boolean
  stale_files: string[]
  sync: 'same' | 'a' | 'differ' | 'b' | 'unknown'
  result?: Record<string, any> | null
}

export interface AppState {
  host: string
  host_label: string
  is_remote: boolean
  connected: boolean
  error: string
  transport: TransportState
  configured: boolean
  why_not_configured: string
  output_devices: string[]
  surround_steer?: boolean
  can_steer?: boolean
  loudness?: boolean
  loudness_ref?: number
  profiles: ProfileSummary[]
  measurements: string[]
  targets: string[]
  layouts: string[]
}

export interface RoutingPayload {
  host: string
  config: HardwareConfig
  shown_layout: string
  cards: { multi_device?: boolean; cards?: Array<{ id: string; name?: string; out: number; in: number }> }
  devices: Array<{ name: string; in: number; out: number; source_label?: string; source_device?: string }>
  sources: Array<Record<string, any>>
  problems: string[]
  warnings: string[]
  why_not_configured: string
  input_formats: Array<{ key: string; label: string }>
  layouts: string[]
}

export interface XYCurve {
  f: number[]
  db: number[]
}

export interface LiveTelemetry {
  capture_rms: number[]
  playback_peak: number[]
  capture_db: number
  peak_db: number
  spectrum: XYCurve | null
}

export interface BluetoothDevice {
  mac: string
  name: string
  connected: boolean
  trusted: boolean
}

export interface BluetoothState {
  available: boolean
  adapter: {
    name?: string
    powered?: boolean
    discoverable?: boolean
    pairable?: boolean
  }
  devices: BluetoothDevice[]
  error?: string
}

export interface DiagnosisFinding {
  key: string
  title: string
  severity: 'good' | 'minor' | 'moderate' | 'severe' | string
  detail: string
  fix: string
  metric?: number
}

export interface MeasurementDetail {
  name: string
  fs: number
  n_positions: number
  groups: string[]
  meta: Record<string, any>
  curves: Array<{ label: string; f: number[]; db: number[] }>
  summary?: string
  findings: DiagnosisFinding[]
}
