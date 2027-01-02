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
  newer_measurement?: string
  stale: boolean
  stale_files: string[]
  sync: 'same' | 'a' | 'differ' | 'b' | 'unknown'
  result?: Record<string, any> | null
}

export interface MeasurementMeta {
  name: string
  series: string
  version: number
  parent: string
  note: string
  date: string
  layout: string
  room_temp_c: number | null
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
  measurement_metas?: MeasurementMeta[]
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

export type RoomUnit = 'cm' | 'in'

export interface RoomOpening {
  id: string
  type: 'window' | 'door' | 'open'
  offset_m: number
  width_m: number
}

export interface RoomWallMeta {
  edge: number
  material: 'hard' | 'drywall' | 'window' | 'open' | 'absorptive'
  openings: RoomOpening[]
}

export interface RoomPoint3D {
  x: number
  y: number
  height_m: number
}

export interface RoomObject {
  id: string
  kind: string
  label: string
  shape: 'rect' | 'circle'
  x: number
  y: number
  width_m: number
  depth_m: number
  height_m: number
  floor_to_ceiling: boolean
  rotation_deg: number
  role: 'reflective' | 'absorptive' | 'diffusive'
}

export interface RoomModel {
  unit: RoomUnit
  ceiling_m: number
  ear_height_m: number
  speaker_height_m: number
  polygon: Array<[number, number]>
  walls: RoomWallMeta[]
  seat: RoomPoint3D
  speakers: Record<string, RoomPoint3D>
  objects: RoomObject[]
}

export interface RoomSpeakerDef {
  ch: number
  label: string
  role: string
}

export interface RoomSpeakerCheck {
  ch: number
  label: string
  role: string
  drawn_m: number
  drawn_rel_m: number
  measured_m: number | null
  measured_rel_m: number | null
  absolute: boolean
  diff_m: number | null
}

export interface RoomReflection {
  kind: 'wall' | 'ceiling' | 'floor' | 'object'
  ch: number
  speaker: string
  edge: number
  wall_name: string
  offset_m: number
  wall_len_m: number
  hit: [number, number]
  surface: string
  note: string
  surplus_m: number
  delay_ms: number
  direct_m: number
  object_id?: string
  measured?: {
    delay_ms: number
    surplus_m: number
    level_db: number
    verdict: string
    margin_db: number
  } | null
  match_err_m?: number | null
}

export interface RoomEllipse {
  ch: number
  speaker: string
  cx: number
  cy: number
  rx: number
  ry: number
  angle_deg: number
  surplus_m: number
  delay_ms: number
  level_db: number
}

export interface RoomMode {
  freq_hz: number
  seat_pressure: number
  measured_peak?: { freq_hz: number; excess_db: number } | null
  measured_ringing?: { freq_hz: number; decay_ms: number } | null
  grid: {
    nx: number
    ny: number
    x0: number
    y0: number
    hx: number
    hy: number
    values: number[]
  }
}

export interface RoomRecommendationDelta {
  status: 'improved' | 'worse' | 'unchanged'
  metric: string
  before: number
  after: number
  change: number
  summary: string
}

export interface RoomRecommendation {
  id: string
  rank?: number
  category: 'reflection' | 'bass' | 'sbir'
  severity: 'good' | 'minor' | 'moderate' | 'severe' | string
  score: number
  title: string
  proof: string
  treatment: string
  why_not_dsp: string
  delta?: RoomRecommendationDelta
  zone: {
    kind: string
    edge?: number
    hit?: [number, number]
    offset_m?: number
    object_id?: string
    points?: Array<[number, number]>
    mode_freq_hz?: number
  }
  speakers: string[]
  reflection_indices?: number[]
  mode_index?: number
}

export interface RoomResolvedSpot {
  id: string
  category: string
  title: string
  before_proof: string
  zone: RoomRecommendation['zone']
  status: 'resolved'
}

export interface RoomComparison {
  baseline_name: string
  improved_count: number
  resolved_count: number
  worse_count: number
  avg_reflection_delta_db: number | null
  worst_ring_before_ms: number | null
  worst_ring_after_ms: number | null
  ring_delta_ms: number | null
  resolved: RoomResolvedSpot[]
  headline: string
}

export interface RoomAnalysisResponse {
  room: RoomModel
  active_speakers: RoomSpeakerDef[]
  speaker_checks: RoomSpeakerCheck[]
  reflections: RoomReflection[]
  ellipses: RoomEllipse[]
  modes: RoomMode[]
  sbir: Array<Record<string, any>>
  recommendations: RoomRecommendation[]
  comparison?: RoomComparison
  compare_measurement?: string
  revisions?: MeasurementMeta[]
  measurement_metas?: MeasurementMeta[]
  dsp_handled: Array<{ key: string; title: string; severity: string; note: string }>
  has_measurement: boolean
  n_seats?: number
  measurement_summary: string
  object_presets: Record<string, any>
  selected_profile: string
  selected_measurement: string
  profiles: string[]
  measurements: string[]
  saved?: boolean
}
