import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Check,
  ChevronDown,
  ChevronRight,
  Circle,
  Layers,
  Plus,
  RefreshCw,
  Ruler,
  Sliders,
  Sparkles,
  Square,
  Trash2,
  Volume2,
} from 'lucide-react'
import { api } from '../api'
import type {
  AppState,
  RoomAnalysisResponse,
  RoomModel,
  RoomObject,
  RoomOpening,
  RoomRecommendation,
  RoomUnit,
  RoomWallMeta,
} from '../types'

const INCH_M = 0.0254

function mToUnit(m: number, unit: RoomUnit): number {
  return unit === 'cm' ? Math.round(m * 100) : Math.round((m / INCH_M) * 10) / 10
}

function formatLen(m: number, unit: RoomUnit): string {
  if (unit === 'cm') return `${Math.round(m * 100)} cm`
  return `${(m / INCH_M).toFixed(1)}"`
}

function parseLenInput(raw: string, unit: RoomUnit): number | null {
  const s = raw.trim().toLowerCase()
  if (!s) return null
  // Support feet + inches like 14' 10" or 14'10
  const ftIn = s.match(/^(\d+(?:\.\d+)?)\s*'\s*(\d+(?:\.\d+)?)?\s*"?$/)
  if (ftIn) {
    const ft = parseFloat(ftIn[1])
    const inch = ftIn[2] ? parseFloat(ftIn[2]) : 0
    return (ft * 12 + inch) * INCH_M
  }
  if (s.endsWith('m') && !s.endsWith('cm')) {
    const v = parseFloat(s.slice(0, -1))
    return Number.isFinite(v) ? v : null
  }
  if (s.endsWith('cm')) {
    const v = parseFloat(s.slice(0, -2))
    return Number.isFinite(v) ? v / 100 : null
  }
  if (s.endsWith('"') || s.endsWith('in')) {
    const v = parseFloat(s.replace(/("|in)$/, ''))
    return Number.isFinite(v) ? v * INCH_M : null
  }
  const v = parseFloat(s)
  if (!Number.isFinite(v)) return null
  return unit === 'cm' ? v / 100 : v * INCH_M
}

function snapM(m: number, unit: RoomUnit): number {
  if (unit === 'cm') return Math.round(m * 100) / 100 // 1 cm
  const halfIn = INCH_M * 0.5
  return Math.round(m / halfIn) * halfIn
}

function polyBounds(poly: Array<[number, number]>) {
  let minX = Infinity
  let minY = Infinity
  let maxX = -Infinity
  let maxY = -Infinity
  for (const [x, y] of poly) {
    if (x < minX) minX = x
    if (y < minY) minY = y
    if (x > maxX) maxX = x
    if (y > maxY) maxY = y
  }
  if (!Number.isFinite(minX)) return { minX: 0, minY: 0, maxX: 4.5, maxY: 5.4, w: 4.5, h: 5.4 }
  return { minX, minY, maxX, maxY, w: Math.max(0.5, maxX - minX), h: Math.max(0.5, maxY - minY) }
}

function edgeGeom(poly: Array<[number, number]>, i: number) {
  const a = poly[i]
  const b = poly[(i + 1) % poly.length]
  const dx = b[0] - a[0]
  const dy = b[1] - a[1]
  const len = Math.hypot(dx, dy) || 1e-6
  const tx = dx / len
  const ty = dy / len
  // Inward normal for CW (+y down) polygon
  const nx = -ty
  const ny = tx
  return { a, b, len, tx, ty, nx, ny, mid: [(a[0] + b[0]) * 0.5, (a[1] + b[1]) * 0.5] as [number, number] }
}

function wallLabel(poly: Array<[number, number]>, i: number): string {
  const { nx, ny } = edgeGeom(poly, i)
  if (Math.abs(ny) >= Math.abs(nx)) return ny > 0 ? 'Front wall' : 'Back wall'
  return nx > 0 ? 'Left wall' : 'Right wall'
}

interface WallWitness {
  edge: number
  label: string
  dist_m: number
  foot: [number, number]
  nx: number
  ny: number
}

function nearestTwoWalls(x: number, y: number, poly: Array<[number, number]>): WallWitness[] {
  const cands: WallWitness[] = []
  for (let i = 0; i < poly.length; i++) {
    const { a, len, tx, ty, nx, ny } = edgeGeom(poly, i)
    const proj = (x - a[0]) * tx + (y - a[1]) * ty
    const clamped = Math.max(0, Math.min(len, proj))
    const fx = a[0] + clamped * tx
    const fy = a[1] + clamped * ty
    const perp = (x - a[0]) * nx + (y - a[1]) * ny
    if (perp < -0.05) continue
    const dist = Math.hypot(x - fx, y - fy)
    cands.push({
      edge: i,
      label: wallLabel(poly, i),
      dist_m: dist,
      foot: [fx, fy],
      nx,
      ny,
    })
  }
  cands.sort((a, b) => a.dist_m - b.dist_m)
  if (cands.length <= 1) return cands
  // Pick closest wall + closest roughly orthogonal wall
  const first = cands[0]
  const ortho = cands.find(
    (c) => c.edge !== first.edge && Math.abs(c.nx * first.nx + c.ny * first.ny) < 0.65
  )
  return ortho ? [first, ortho] : cands.slice(0, 2)
}

type Selection =
  | { type: 'speaker'; label: string }
  | { type: 'seat' }
  | { type: 'object'; id: string }
  | { type: 'wall'; edge: number }
  | null

type DragState =
  | { type: 'speaker'; label: string }
  | { type: 'seat' }
  | { type: 'object'; id: string; ox: number; oy: number }
  | { type: 'vertex'; index: number }
  | { type: 'wall'; edge: number; startMouse: [number, number]; startPoly: Array<[number, number]> }
  | { type: 'opening'; edge: number; openingId: string; startOffset: number; startProj: number }
  | null

const PRESET_LIST: Array<{ kind: string; name: string; desc: string; shape: 'rect' | 'circle' }> = [
  { kind: 'sofa', name: 'Sofa', desc: '220 × 95 cm · soft / absorptive', shape: 'rect' },
  { kind: 'armchair', name: 'Armchair', desc: '95 × 90 cm · soft / absorptive', shape: 'rect' },
  { kind: 'rug', name: 'Rug / Carpet', desc: '240 × 170 cm · floor absorptive', shape: 'rect' },
  { kind: 'table', name: 'Coffee Table', desc: '120 × 65 cm · hard / reflective', shape: 'rect' },
  { kind: 'console', name: 'TV / Media Console', desc: '180 × 45 cm · hard / reflective', shape: 'rect' },
  { kind: 'bookshelf', name: 'Bookshelf', desc: '160 × 35 cm · diffusive', shape: 'rect' },
  { kind: 'dining_table', name: 'Dining Table / Desk', desc: '180 × 90 cm · hard / reflective', shape: 'rect' },
  { kind: 'fireplace', name: 'Fireplace / Column', desc: 'Ø 95 cm · floor-to-ceiling · reflective', shape: 'circle' },
  { kind: 'box', name: 'Custom Box', desc: '100 × 60 cm · any rectangular piece', shape: 'rect' },
  { kind: 'cylinder', name: 'Custom Cylinder', desc: 'Ø 80 cm · any round piece', shape: 'circle' },
]

function severityStyle(sev: string) {
  if (sev === 'severe') return { badge: 'bg-[#E06C65]/20 text-[#F28B82] border-[#E06C65]/40', dot: '#E06C65' }
  if (sev === 'moderate') return { badge: 'bg-[#E5A93C]/20 text-[#F2C97D] border-[#E5A93C]/40', dot: '#E5A93C' }
  return { badge: 'bg-[#60A5FA]/15 text-[#93C5FD] border-[#60A5FA]/35', dot: '#60A5FA' }
}

function heatColor(v: number): string {
  // Smooth warm studio palette: transparent -> deep amber -> warm red
  const t = Math.max(0, Math.min(1, v))
  if (t < 0.25) return `rgba(212, 163, 89, ${(t * 0.5).toFixed(3)})`
  if (t < 0.65) {
    const k = (t - 0.25) / 0.4
    const r = Math.round(212 + k * 28)
    const g = Math.round(163 - k * 55)
    const b = Math.round(89 - k * 20)
    return `rgba(${r}, ${g}, ${b}, ${(0.12 + k * 0.28).toFixed(3)})`
  }
  const k = (t - 0.65) / 0.35
  return `rgba(224, ${Math.round(108 - k * 35)}, ${Math.round(85 - k * 20)}, ${(0.40 + k * 0.30).toFixed(3)})`
}

export function RoomView({ state }: { state: AppState | null }) {
  const [data, setData] = useState<RoomAnalysisResponse | null>(null)
  const [room, setRoom] = useState<RoomModel | null>(null)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  const [selectedProfile, setSelectedProfile] = useState('')
  const [selectedMeasurement, setSelectedMeasurement] = useState('')
  const [compareMeasurement, setCompareMeasurement] = useState('')

  const [selection, setSelection] = useState<Selection>(null)
  const [activeRecId, setActiveRecId] = useState<string | null>(null)
  const [hoveredRecId, setHoveredRecId] = useState<string | null>(null)

  // Visualization layer toggles
  const [showImpact, setShowImpact] = useState(true)
  const [showReflections, setShowReflections] = useState(false)
  const [showModes, setShowModes] = useState(false)
  const [showEllipses, setShowEllipses] = useState(false)
  const [selectedModeIdx, setSelectedModeIdx] = useState(0)

  // UI popovers / drawers
  const [addMenuOpen, setAddMenuOpen] = useState(false)
  const [addMenuAlign, setAddMenuAlign] = useState<'left' | 'right'>('left')
  const [dspOpen, setDspOpen] = useState(false)
  const [checksOpen, setChecksOpen] = useState(false)
  const [editingWallLen, setEditingWallLen] = useState<{ edge: number; value: string } | null>(null)
  const [customShape, setCustomShape] = useState(false)

  // Quick box size inputs (for rectangular rooms)
  const [rectW, setRectW] = useState('')
  const [rectD, setRectD] = useState('')
  const [ceilInput, setCeilInput] = useState('')

  const svgRef = useRef<SVGSVGElement | null>(null)
  const dragRef = useRef<DragState>(null)
  const dragStartRoomRef = useRef<RoomModel | null>(null)
  const undoStackRef = useRef<RoomModel[]>([])
  const redoStackRef = useRef<RoomModel[]>([])
  const saveTimerRef = useRef<number | null>(null)
  const saveSeqRef = useRef<number>(0)
  const latestRoomRef = useRef<RoomModel | null>(null)

  const pushUndoSnapshot = useCallback((snap: RoomModel | null) => {
    if (!snap) return
    const cloned: RoomModel = JSON.parse(JSON.stringify(snap))
    const stack = undoStackRef.current
    if (stack.length > 0 && JSON.stringify(stack[stack.length - 1]) === JSON.stringify(cloned)) {
      return
    }
    stack.push(cloned)
    if (stack.length > 50) stack.shift()
    redoStackRef.current = []
  }, [])

  const syncQuickInputs = useCallback((r: RoomModel) => {
    const b = polyBounds(r.polygon)
    setRectW(String(mToUnit(b.w, r.unit)))
    setRectD(String(mToUnit(b.h, r.unit)))
    setCeilInput(String(mToUnit(r.ceiling_m, r.unit)))
  }, [])

  const loadRoom = useCallback(
    async (opts?: { profile?: string; measurement?: string; compare?: string }) => {
      setLoading(true)
      setError('')
      try {
        const res = await api.getRoom(opts)
        setData(res)
        setRoom(res.room)
        latestRoomRef.current = res.room
        setSelectedProfile(res.selected_profile || '')
        setSelectedMeasurement(res.selected_measurement || '')
        setCompareMeasurement(res.compare_measurement || '')
        syncQuickInputs(res.room)
        if (res.room.polygon.length !== 4) setCustomShape(true)
      } catch (e: any) {
        setError(e?.message || 'Failed to load room model')
      } finally {
        setLoading(false)
      }
    },
    [syncQuickInputs]
  )

  const hostKey = state?.host ?? ''
  useEffect(() => {
    loadRoom()
  }, [loadRoom, hostKey])

  const commitRoom = useCallback(
    (next: RoomModel, immediate = false, skipHistory = false) => {
      if (!skipHistory && latestRoomRef.current) {
        pushUndoSnapshot(latestRoomRef.current)
      }
      setRoom(next)
      latestRoomRef.current = next
      syncQuickInputs(next)
      const seq = ++saveSeqRef.current
      if (saveTimerRef.current) window.clearTimeout(saveTimerRef.current)
      const doSave = async () => {
        setSaving(true)
        try {
          const res = await api.updateRoom({
            room: next,
            profile: selectedProfile,
            measurement: selectedMeasurement,
            compare: compareMeasurement,
            save: true,
          })
          // Drop stale out-of-order responses so an older POST never snaps a piece back
          if (seq !== saveSeqRef.current) return
          setData(res)
          // Only adopt server-normalized room if user isn't mid-drag
          if (!dragRef.current) {
            setRoom(res.room)
            latestRoomRef.current = res.room
          }
        } catch (e: any) {
          if (seq === saveSeqRef.current) setError(e?.message || 'Save failed')
        } finally {
          if (seq === saveSeqRef.current) setSaving(false)
        }
      }
      if (immediate) {
        doSave()
      } else {
        saveTimerRef.current = window.setTimeout(doSave, 180)
      }
    },
    [selectedProfile, selectedMeasurement, compareMeasurement, syncQuickInputs, pushUndoSnapshot]
  )

  // Global Cmd/Ctrl+Z (Undo) and Shift+Cmd/Ctrl+Z / Ctrl+Y (Redo)
  useEffect(() => {
    const onUndoKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement | null)?.tagName
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return
      const mod = e.metaKey || e.ctrlKey
      if (!mod) return
      const k = e.key.toLowerCase()
      if (k === 'z' && !e.shiftKey) {
        const prev = undoStackRef.current.pop()
        if (!prev) return
        e.preventDefault()
        if (latestRoomRef.current) {
          redoStackRef.current.push(JSON.parse(JSON.stringify(latestRoomRef.current)))
        }
        commitRoom(prev, true, true)
      } else if ((k === 'z' && e.shiftKey) || (k === 'y' && e.ctrlKey)) {
        const next = redoStackRef.current.pop()
        if (!next) return
        e.preventDefault()
        if (latestRoomRef.current) {
          undoStackRef.current.push(JSON.parse(JSON.stringify(latestRoomRef.current)))
        }
        commitRoom(next, true, true)
      }
    }
    window.addEventListener('keydown', onUndoKey)
    return () => window.removeEventListener('keydown', onUndoKey)
  }, [commitRoom])

  // Switch profile or measurement
  const handleSourceChange = async (val: string) => {
    if (val.startsWith('prof:')) {
      const p = val.slice(5)
      setSelectedProfile(p)
      setSelectedMeasurement('')
      await loadRoom({ profile: p, compare: compareMeasurement })
    } else if (val.startsWith('meas:')) {
      const m = val.slice(5)
      setSelectedProfile('')
      setSelectedMeasurement(m)
      // Auto-select parent as comparison baseline if this is a v2+ revision
      const meta = (data?.measurement_metas || []).find((x) => x.name === m)
      const autoCmp = meta?.parent || compareMeasurement
      await loadRoom({ measurement: m, compare: autoCmp !== m ? autoCmp : '' })
    }
  }

  const handleCompareChange = async (cmp: string) => {
    setCompareMeasurement(cmp)
    await loadRoom({
      profile: selectedProfile || undefined,
      measurement: selectedMeasurement || undefined,
      compare: cmp || undefined,
    })
  }

  // SVG viewport transform (in centimetres: 1 m = 100 SVG units so text renders with crisp hinting)
  const S = 100
  const view = useMemo(() => {
    const poly = room?.polygon || [
      [0, 0],
      [4.5, 0],
      [4.5, 5.4],
      [0, 5.4],
    ]
    const b = polyBounds(poly)
    const pad = Math.max(0.85, Math.max(b.w, b.h) * 0.16)
    const vx = (b.minX - pad) * S
    const vy = (b.minY - pad) * S
    const vw = (b.w + pad * 2) * S
    const vh = (b.h + pad * 2) * S
    return { vx, vy, vw, vh, b }
  }, [room?.polygon])

  const clientToWorld = useCallback(
    (clientX: number, clientY: number): [number, number] => {
      const svg = svgRef.current
      if (!svg) return [0, 0]
      const pt = svg.createSVGPoint()
      pt.x = clientX
      pt.y = clientY
      const ctm = svg.getScreenCTM()
      if (!ctm) return [0, 0]
      const wpt = pt.matrixTransform(ctm.inverse())
      return [wpt.x / S, wpt.y / S]
    },
    []
  )

  // Pointer drag handlers
  const handlePointerMove = useCallback(
    (e: React.PointerEvent<SVGSVGElement>) => {
      const drag = dragRef.current
      const cur = latestRoomRef.current
      if (!drag || !cur) return
      const [wx, wy] = clientToWorld(e.clientX, e.clientY)
      const unit = cur.unit
      const sx = snapM(wx, unit)
      const sy = snapM(wy, unit)

      if (drag.type === 'speaker') {
        ++saveSeqRef.current // invalidate any in-flight save while dragging
        const sp = cur.speakers[drag.label]
        if (!sp) return
        const next: RoomModel = {
          ...cur,
          speakers: { ...cur.speakers, [drag.label]: { ...sp, x: sx, y: sy } },
        }
        setRoom(next)
        latestRoomRef.current = next
      } else if (drag.type === 'seat') {
        ++saveSeqRef.current
        const next: RoomModel = { ...cur, seat: { ...cur.seat, x: sx, y: sy } }
        setRoom(next)
        latestRoomRef.current = next
      } else if (drag.type === 'object') {
        ++saveSeqRef.current
        const next: RoomModel = {
          ...cur,
          objects: cur.objects.map((o) =>
            o.id === drag.id ? { ...o, x: snapM(wx - drag.ox, unit), y: snapM(wy - drag.oy, unit) } : o
          ),
        }
        setRoom(next)
        latestRoomRef.current = next
      } else if (drag.type === 'vertex') {
        ++saveSeqRef.current
        const poly = cur.polygon.map((p) => [...p] as [number, number])
        if (!customShape && poly.length === 4) {
          // Keep room strictly rectangular: move dragged corner and align its two adjacent corners
          const i = drag.index
          const opp = poly[(i + 2) % 4]
          // Enforce minimum 1.0 m width/depth from opposite corner
          const minSize = 1.0
          const nx = Math.abs(sx - opp[0]) < minSize ? opp[0] + (sx >= opp[0] ? minSize : -minSize) : sx
          const ny = Math.abs(sy - opp[1]) < minSize ? opp[1] + (sy >= opp[1] ? minSize : -minSize) : sy
          const minX = Math.min(nx, opp[0])
          const maxX = Math.max(nx, opp[0])
          const minY = Math.min(ny, opp[1])
          const maxY = Math.max(ny, opp[1])
          const rectPoly: Array<[number, number]> = [
            [minX, minY],
            [maxX, minY],
            [maxX, maxY],
            [minX, maxY],
          ]
          const next: RoomModel = { ...cur, polygon: rectPoly }
          setRoom(next)
          latestRoomRef.current = next
        } else {
          let nx = sx
          let ny = sy
          // Snap orthogonally to adjacent vertices unless Shift is held
          if (!e.shiftKey) {
            const prev = poly[(drag.index - 1 + poly.length) % poly.length]
            const nextV = poly[(drag.index + 1) % poly.length]
            if (Math.abs(nx - prev[0]) < 0.12) nx = prev[0]
            if (Math.abs(ny - prev[1]) < 0.12) ny = prev[1]
            if (Math.abs(nx - nextV[0]) < 0.12) nx = nextV[0]
            if (Math.abs(ny - nextV[1]) < 0.12) ny = nextV[1]
          }
          poly[drag.index] = [nx, ny]
          const next: RoomModel = { ...cur, polygon: poly }
          setRoom(next)
          latestRoomRef.current = next
        }
      } else if (drag.type === 'wall') {
        ++saveSeqRef.current
        const poly = drag.startPoly.map((p) => [...p] as [number, number])
        const { nx, ny } = edgeGeom(drag.startPoly, drag.edge)
        const dx = wx - drag.startMouse[0]
        const dy = wy - drag.startMouse[1]
        const delta = snapM(dx * nx + dy * ny, unit)
        const i1 = drag.edge
        const i2 = (drag.edge + 1) % poly.length
        poly[i1] = [poly[i1][0] + delta * nx, poly[i1][1] + delta * ny]
        poly[i2] = [poly[i2][0] + delta * nx, poly[i2][1] + delta * ny]
        const next: RoomModel = { ...cur, polygon: poly }
        setRoom(next)
        latestRoomRef.current = next
      } else if (drag.type === 'opening') {
        ++saveSeqRef.current
        const { a, len, tx, ty } = edgeGeom(cur.polygon, drag.edge)
        const curProj = (wx - a[0]) * tx + (wy - a[1]) * ty
        const delta = curProj - drag.startProj
        const nextWalls = cur.walls.map((w) => {
          if (w.edge !== drag.edge) return w
          return {
            ...w,
            openings: w.openings.map((op) => {
              if (op.id !== drag.openingId) return op
              const maxOff = Math.max(0, len - op.width_m)
              const clamped = Math.max(0, Math.min(maxOff, snapM(drag.startOffset + delta, unit)))
              return { ...op, offset_m: Math.round(clamped * 1000) / 1000 }
            }),
          }
        })
        const next: RoomModel = { ...cur, walls: nextWalls }
        setRoom(next)
        latestRoomRef.current = next
      }
    },
    [clientToWorld, customShape]
  )

  const handlePointerUp = useCallback(() => {
    if (!dragRef.current) return
    dragRef.current = null
    const startSnap = dragStartRoomRef.current
    dragStartRoomRef.current = null
    if (latestRoomRef.current) {
      if (startSnap && JSON.stringify(startSnap) !== JSON.stringify(latestRoomRef.current)) {
        pushUndoSnapshot(startSnap)
        commitRoom(latestRoomRef.current, true, true)
      }
    }
  }, [commitRoom, pushUndoSnapshot])

  // Apply quick rectangular W x D x Ceiling
  const applyQuickRect = (wStr: string, dStr: string, cStr: string) => {
    if (!room) return
    const w = parseLenInput(wStr, room.unit)
    const d = parseLenInput(dStr, room.unit)
    const c = parseLenInput(cStr, room.unit)
    const nextPoly: Array<[number, number]> =
      w && d && w >= 1.5 && d >= 1.5
        ? [
            [0, 0],
            [Math.round(w * 1000) / 1000, 0],
            [Math.round(w * 1000) / 1000, Math.round(d * 1000) / 1000],
            [0, Math.round(d * 1000) / 1000],
          ]
        : room.polygon
    const nextCeil = c && c >= 1.8 && c <= 10 ? Math.round(c * 1000) / 1000 : room.ceiling_m
    commitRoom({
      ...room,
      polygon: nextPoly,
      ceiling_m: nextCeil,
      objects: room.objects.map((o) => (o.floor_to_ceiling ? { ...o, height_m: nextCeil } : o)),
    })
  }

  const applyCeilingOnly = (cStr: string) => {
    if (!room) return
    const c = parseLenInput(cStr, room.unit)
    if (!c || c < 1.8 || c > 10) return
    const nextCeil = Math.round(c * 1000) / 1000
    commitRoom({
      ...room,
      ceiling_m: nextCeil,
      objects: room.objects.map((o) => (o.floor_to_ceiling ? { ...o, height_m: nextCeil } : o)),
    })
  }

  // Apply exact wall length edit
  const applyWallLength = (edgeIdx: number, rawVal: string) => {
    setEditingWallLen(null)
    if (!room) return
    const targetLen = parseLenInput(rawVal, room.unit)
    if (!targetLen || targetLen < 0.4) return
    const poly = room.polygon.map((p) => [...p] as [number, number])
    const { a, len, tx, ty } = edgeGeom(poly, edgeIdx)
    const i2 = (edgeIdx + 1) % poly.length
    const delta = targetLen - len
    // If axis-aligned 4-wall rectangle, shift opposite parallel vertex too to preserve rectangle
    if (poly.length === 4 && (Math.abs(tx) < 1e-3 || Math.abs(ty) < 1e-3)) {
      const i3 = (edgeIdx + 2) % 4
      poly[i2] = [poly[i2][0] + delta * tx, poly[i2][1] + delta * ty]
      poly[i3] = [poly[i3][0] + delta * tx, poly[i3][1] + delta * ty]
    } else {
      poly[i2] = [a[0] + targetLen * tx, a[1] + targetLen * ty]
    }
    commitRoom({ ...room, polygon: poly }, true)
  }

  // Split a wall at its midpoint to form L-shapes / alcoves
  const splitWall = (edgeIdx: number) => {
    if (!room) return
    const { mid } = edgeGeom(room.polygon, edgeIdx)
    const poly = [...room.polygon]
    poly.splice(edgeIdx + 1, 0, [Math.round(mid[0] * 1000) / 1000, Math.round(mid[1] * 1000) / 1000])
    commitRoom({ ...room, polygon: poly, walls: [] }, true)
  }

  const removeCorner = (idx: number) => {
    if (!room || room.polygon.length <= 3) return
    const poly = room.polygon.filter((_, i) => i !== idx)
    commitRoom({ ...room, polygon: poly, walls: [] }, true)
  }

  const addPresetObject = (kind: string) => {
    if (!room) return
    setAddMenuOpen(false)
    const preset = data?.object_presets?.[kind] || {
      label: 'Object',
      shape: 'rect',
      width_m: 1.0,
      depth_m: 0.6,
      height_m: 0.9,
      floor_to_ceiling: false,
      role: 'reflective',
    }
    const b = polyBounds(room.polygon)
    const id = `obj_${Date.now().toString(36)}`
    const obj: RoomObject = {
      id,
      kind,
      label: preset.label,
      shape: preset.shape,
      x: Math.round((b.minX + b.w * 0.35) * 100) / 100,
      y: Math.round((b.minY + b.h * 0.45) * 100) / 100,
      width_m: preset.width_m,
      depth_m: preset.depth_m,
      height_m: preset.floor_to_ceiling ? room.ceiling_m : preset.height_m,
      floor_to_ceiling: Boolean(preset.floor_to_ceiling),
      rotation_deg: 0,
      role: preset.role,
    }
    const next = { ...room, objects: [...room.objects, obj] }
    setSelection({ type: 'object', id })
    commitRoom(next, true)
  }

  const updateObject = (id: string, patch: Partial<RoomObject>) => {
    if (!room) return
    const next: RoomModel = {
      ...room,
      objects: room.objects.map((o) => {
        if (o.id !== id) return o
        const updated = { ...o, ...patch }
        if (updated.shape === 'circle') updated.depth_m = updated.width_m
        if (updated.floor_to_ceiling) updated.height_m = room.ceiling_m
        return updated
      }),
    }
    commitRoom(next)
  }

  const deleteObject = (id: string) => {
    if (!room) return
    setSelection(null)
    commitRoom({ ...room, objects: room.objects.filter((o) => o.id !== id) }, true)
  }

  // Arrow-key fine-tuning for selected speaker, piece, or Mic Position 1
  useEffect(() => {
    if (!selection || selection.type === 'wall') return
    const onKeyDown = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement | null)?.tagName
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return
      const cur = latestRoomRef.current
      if (!cur) return

      if (e.key === 'Escape') {
        setSelection(null)
        return
      }
      if ((e.key === 'Delete' || e.key === 'Backspace') && selection.type === 'object') {
        e.preventDefault()
        setSelection(null)
        commitRoom({ ...cur, objects: cur.objects.filter((o) => o.id !== selection.id) }, true)
        return
      }

      const step = (cur.unit === 'cm' ? 0.01 : INCH_M * 0.5) * (e.shiftKey ? 10 : 1)
      let dx = 0
      let dy = 0
      if (e.key === 'ArrowLeft') dx = -step
      else if (e.key === 'ArrowRight') dx = step
      else if (e.key === 'ArrowUp') dy = -step
      else if (e.key === 'ArrowDown') dy = step
      else return

      e.preventDefault()
      ++saveSeqRef.current
      if (selection.type === 'speaker') {
        const sp = cur.speakers[selection.label]
        if (!sp) return
        commitRoom({
          ...cur,
          speakers: {
            ...cur.speakers,
            [selection.label]: {
              ...sp,
              x: Math.round((sp.x + dx) * 1000) / 1000,
              y: Math.round((sp.y + dy) * 1000) / 1000,
            },
          },
        })
      } else if (selection.type === 'seat') {
        commitRoom({
          ...cur,
          seat: {
            ...cur.seat,
            x: Math.round((cur.seat.x + dx) * 1000) / 1000,
            y: Math.round((cur.seat.y + dy) * 1000) / 1000,
          },
        })
      } else if (selection.type === 'object') {
        commitRoom({
          ...cur,
          objects: cur.objects.map((o) =>
            o.id === selection.id
              ? {
                  ...o,
                  x: Math.round((o.x + dx) * 1000) / 1000,
                  y: Math.round((o.y + dy) * 1000) / 1000,
                }
              : o
          ),
        })
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [selection, commitRoom])

  const updateWallMeta = (edge: number, updater: (prev: RoomWallMeta) => RoomWallMeta) => {
    if (!room) return
    const existing = room.walls.find((w) => w.edge === edge) || {
      edge,
      material: 'hard' as const,
      openings: [],
    }
    const updated = updater(existing)
    const others = room.walls.filter((w) => w.edge !== edge)
    commitRoom({ ...room, walls: [...others, updated] }, true)
  }

  // Move selected item to exact perpendicular distance from a witness wall
  const moveSelectedFromWall = (witness: WallWitness, rawVal: string) => {
    if (!room || !selection) return
    const targetDist = parseLenInput(rawVal, room.unit)
    if (targetDist === null || targetDist < 0) return
    const delta = targetDist - witness.dist_m
    const dx = delta * witness.nx
    const dy = delta * witness.ny
    if (selection.type === 'speaker') {
      const sp = room.speakers[selection.label]
      if (!sp) return
      commitRoom(
        {
          ...room,
          speakers: {
            ...room.speakers,
            [selection.label]: {
              ...sp,
              x: Math.round((sp.x + dx) * 1000) / 1000,
              y: Math.round((sp.y + dy) * 1000) / 1000,
            },
          },
        },
        true
      )
    } else if (selection.type === 'seat') {
      commitRoom(
        {
          ...room,
          seat: {
            ...room.seat,
            x: Math.round((room.seat.x + dx) * 1000) / 1000,
            y: Math.round((room.seat.y + dy) * 1000) / 1000,
          },
        },
        true
      )
    } else if (selection.type === 'object') {
      const ob = room.objects.find((o) => o.id === selection.id)
      if (!ob) return
      updateObject(ob.id, {
        x: Math.round((ob.x + dx) * 1000) / 1000,
        y: Math.round((ob.y + dy) * 1000) / 1000,
      })
    }
  }

  // Active spotlighted recommendation (hovered takes precedence over clicked)
  const spotlightRec: RoomRecommendation | null = useMemo(() => {
    const id = hoveredRecId || activeRecId
    if (!id || !data) return null
    return data.recommendations.find((r) => r.id === id) || null
  }, [hoveredRecId, activeRecId, data])

  // Active bass mode to display (either from spotlighted bass card or manual toggle)
  const activeMode = useMemo(() => {
    if (!data?.modes?.length) return null
    if (spotlightRec?.category === 'bass' && typeof spotlightRec.mode_index === 'number') {
      return data.modes[spotlightRec.mode_index] || data.modes[0]
    }
    if (showModes) {
      return data.modes[selectedModeIdx] || data.modes[0]
    }
    return null
  }, [data?.modes, spotlightRec, showModes, selectedModeIdx])

  // Reflections to render on canvas
  const visibleReflections = useMemo(() => {
    if (!data?.reflections) return []
    if (spotlightRec?.category === 'reflection' && spotlightRec.reflection_indices?.length) {
      return spotlightRec.reflection_indices
        .map((i) => data.reflections[i])
        .filter(Boolean)
    }
    if (showReflections) {
      // Show matched reflections if measurement exists, else earliest wall reflections
      const matched = data.reflections.filter((r) => r.measured)
      return matched.length ? matched : data.reflections.filter((r) => r.kind === 'wall').slice(0, 6)
    }
    return []
  }, [data?.reflections, spotlightRec, showReflections])

  // Witness lines for currently selected speaker, seat, or object
  const selectedPoint = useMemo(() => {
    if (!room || !selection) return null
    if (selection.type === 'speaker') {
      const sp = room.speakers[selection.label]
      return sp ? { x: sp.x, y: sp.y, height_m: sp.height_m, name: selection.label } : null
    }
    if (selection.type === 'seat') {
      return { x: room.seat.x, y: room.seat.y, height_m: room.seat.height_m, name: 'Listening Seat' }
    }
    if (selection.type === 'object') {
      const ob = room.objects.find((o) => o.id === selection.id)
      return ob ? { x: ob.x, y: ob.y, height_m: ob.height_m, name: ob.label } : null
    }
    return null
  }, [room, selection])

  const witnesses = useMemo(() => {
    if (!room || !selectedPoint) return []
    return nearestTwoWalls(selectedPoint.x, selectedPoint.y, room.polygon)
  }, [room, selectedPoint])

  if (loading && !room) {
    return (
      <div className="max-w-md mx-auto py-24 text-center text-xs tracking-wide uppercase text-[#7C8089] flex flex-col items-center gap-3">
        <RefreshCw className="w-4 h-4 animate-spin text-[#D4A359]" />
        Loading room acoustic model...
      </div>
    )
  }

  if (!room || !data) {
    return (
      <div className="max-w-lg mx-auto py-20 px-6 text-center text-xs text-[#E06C65]">
        {error || 'Could not load room model.'}
      </div>
    )
  }

  const unit = room.unit
  const activeSpeakers = data.active_speakers || []
  const sourceSelectValue = selectedProfile
    ? `prof:${selectedProfile}`
    : selectedMeasurement
    ? `meas:${selectedMeasurement}`
    : ''

  // Check if selected speaker has a measured distance for the dashed arc
  const selectedSpeakerCheck =
    selection?.type === 'speaker'
      ? data.speaker_checks.find((c) => c.label === selection.label) || null
      : null

  return (
    <div className="max-w-[1440px] mx-auto px-5 py-5 space-y-4">
      {/* Top Studio Toolbar */}
      <div className="rounded-lg studio-panel px-4 py-3 flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3">
          {/* Profile / Measurement Picker */}
          <div className="flex items-center gap-2">
            <span className="text-[10px] uppercase tracking-wider text-[#7C8089] font-medium">
              Profile / Meas
            </span>
            <select
              value={sourceSelectValue}
              onChange={(e) => handleSourceChange(e.target.value)}
              className="bg-[#0B0C0E] border border-[#262932] rounded px-2.5 py-1.5 text-xs text-[#ECEAE4] focus:outline-none focus:border-[#D4A359]"
            >
              {data.profiles.length > 0 && (
                <optgroup label="Profiles (auto speaker set)">
                  {data.profiles.map((p) => (
                    <option key={`p_${p}`} value={`prof:${p}`}>
                      {p}
                    </option>
                  ))}
                </optgroup>
              )}
              {data.measurements.length > 0 && (
                <optgroup label="Measurements">
                  {data.measurements.map((m) => (
                    <option key={`m_${m}`} value={`meas:${m}`}>
                      {m}
                    </option>
                  ))}
                </optgroup>
              )}
              {data.profiles.length === 0 && data.measurements.length === 0 && (
                <option value="">No saved profile (2.0 default)</option>
              )}
            </select>
            <span className="text-[11px] font-mono-tech text-[#8C8F96] bg-[#16181D] border border-[#242730] px-2 py-1 rounded">
              {activeSpeakers.map((s) => s.label).join(' · ')}
            </span>

            {data.measurements.length >= 2 && (
              <div className="flex items-center gap-1.5 ml-1">
                <span className="text-[10px] uppercase tracking-wider text-[#7C8089] font-medium">
                  Compare
                </span>
                <select
                  value={compareMeasurement}
                  onChange={(e) => handleCompareChange(e.target.value)}
                  className="bg-[#0B0C0E] border border-[#262932] rounded px-2 py-1.5 text-xs text-[#C8C6BE] focus:outline-none focus:border-[#4ADE80]"
                >
                  <option value="">Off</option>
                  {data.measurements
                    .filter((m) => m !== data.selected_measurement)
                    .map((m) => {
                      const mm = (data.measurement_metas || []).find((x) => x.name === m)
                      const tag = mm && mm.version > 1 ? ` (v${mm.version})` : ''
                      return (
                        <option key={`cmp_${m}`} value={m}>
                          vs {m}{tag}
                        </option>
                      )
                    })}
                </select>
              </div>
            )}
          </div>

          <div className="h-5 w-px bg-[#23262E] hidden md:block" />

          {/* Quick Tape-Measure Room Dimensions */}
          <div className="flex items-center gap-1.5 text-xs">
            <Ruler className="w-3.5 h-3.5 text-[#D4A359]" />
            <input
              title="Room width"
              value={rectW}
              onChange={(e) => setRectW(e.target.value)}
              onBlur={() => applyQuickRect(rectW, rectD, ceilInput)}
              onKeyDown={(e) => e.key === 'Enter' && applyQuickRect(rectW, rectD, ceilInput)}
              className="w-16 bg-[#0B0C0E] border border-[#262932] rounded px-2 py-1 text-xs font-mono-tech text-right text-[#ECEAE4] focus:outline-none focus:border-[#D4A359]"
            />
            <span className="text-[#666A73]">×</span>
            <input
              title="Room depth"
              value={rectD}
              onChange={(e) => setRectD(e.target.value)}
              onBlur={() => applyQuickRect(rectW, rectD, ceilInput)}
              onKeyDown={(e) => e.key === 'Enter' && applyQuickRect(rectW, rectD, ceilInput)}
              className="w-16 bg-[#0B0C0E] border border-[#262932] rounded px-2 py-1 text-xs font-mono-tech text-right text-[#ECEAE4] focus:outline-none focus:border-[#D4A359]"
            />
            <span className="text-[#666A73] ml-1">H</span>
            <input
              title="Ceiling height"
              value={ceilInput}
              onChange={(e) => setCeilInput(e.target.value)}
              onBlur={() => applyCeilingOnly(ceilInput)}
              onKeyDown={(e) => e.key === 'Enter' && applyCeilingOnly(ceilInput)}
              className="w-14 bg-[#0B0C0E] border border-[#262932] rounded px-2 py-1 text-xs font-mono-tech text-right text-[#ECEAE4] focus:outline-none focus:border-[#D4A359]"
            />
            {/* Unit toggle */}
            <div className="flex rounded bg-[#090A0C] border border-[#242730] p-0.5 ml-1">
              {(['cm', 'in'] as RoomUnit[]).map((u) => (
                <button
                  key={u}
                  onClick={() => commitRoom({ ...room, unit: u }, true)}
                  className={`px-2 py-0.5 rounded text-[10px] font-mono-tech uppercase cursor-pointer transition ${
                    unit === u ? 'bg-[#1D2026] text-[#E6BC78]' : 'text-[#7C8089] hover:text-[#ECEAE4]'
                  }`}
                >
                  {u}
                </button>
              ))}
            </div>
          </div>
        </div>

        {/* Right Toolbar Actions: Add Piece + Reset + Save status */}
        <div className="flex items-center gap-2">
          <div className="relative">
            <button
              onClick={(e) => {
                const rect = e.currentTarget.getBoundingClientRect()
                setAddMenuAlign(rect.left < 280 ? 'left' : 'right')
                setAddMenuOpen((v) => !v)
              }}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-[#D4A359] hover:bg-[#E6BC78] text-[#0C0D0F] text-xs font-semibold transition cursor-pointer"
            >
              <Plus className="w-3.5 h-3.5" />
              Add Piece
              <ChevronDown className="w-3 h-3 opacity-70" />
            </button>
            {addMenuOpen && (
              <div
                className={`absolute ${
                  addMenuAlign === 'left' ? 'left-0' : 'right-0'
                } mt-1.5 w-64 max-h-96 overflow-y-auto rounded-lg bg-[#14161B] border border-[#2A2E38] shadow-2xl z-30 py-1.5`}
              >
                <div className="px-3 py-1 text-[10px] uppercase tracking-wider text-[#7C8089]">
                  Furniture & Architectural Pieces
                </div>
                {PRESET_LIST.map((p) => (
                  <button
                    key={p.kind}
                    onClick={() => addPresetObject(p.kind)}
                    className="w-full text-left px-3 py-2 hover:bg-[#1E2129] flex items-start gap-2.5 cursor-pointer transition"
                  >
                    {p.shape === 'circle' ? (
                      <Circle className="w-3.5 h-3.5 text-[#D4A359] mt-0.5 shrink-0" />
                    ) : (
                      <Square className="w-3.5 h-3.5 text-[#8C8F96] mt-0.5 shrink-0" />
                    )}
                    <div>
                      <div className="text-xs font-medium text-[#ECEAE4]">{p.name}</div>
                      <div className="text-[10px] text-[#7C8089]">{p.desc}</div>
                    </div>
                  </button>
                ))}
              </div>
            )}
          </div>

          <label
            title="Enable free corner dragging and wall splitting for L-shaped or non-rectangular rooms"
            className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md border border-[#262932] bg-[#16181C] hover:border-[#3A3E48] text-[11px] text-[#9A9DA6] hover:text-[#ECEAE4] cursor-pointer select-none"
          >
            <input
              type="checkbox"
              checked={customShape}
              onChange={(e) => {
                const on = e.target.checked
                setCustomShape(on)
                if (!on) {
                  const b = polyBounds(room.polygon)
                  commitRoom(
                    {
                      ...room,
                      polygon: [
                        [0, 0],
                        [Math.round(b.w * 100) / 100, 0],
                        [Math.round(b.w * 100) / 100, Math.round(b.h * 100) / 100],
                        [0, Math.round(b.h * 100) / 100],
                      ],
                      walls: [],
                    },
                    true
                  )
                }
              }}
              className="accent-[#D4A359]"
            />
            Custom shape
          </label>

          <div className="text-[11px] text-[#7C8089] font-mono-tech flex items-center gap-1 min-w-[66px] justify-end">
            {saving ? (
              <>
                <RefreshCw className="w-3 h-3 animate-spin text-[#D4A359]" />
                <span>Calc…</span>
              </>
            ) : (
              <>
                <Check className="w-3 h-3 text-[#4ADE80]" />
                <span>Saved</span>
              </>
            )}
          </div>
        </div>
      </div>

      {error && (
        <div className="rounded-md bg-[#E06C65]/15 border border-[#E06C65]/40 px-3 py-2 text-xs text-[#F28B82]">
          {error}
        </div>
      )}

      {/* Main Two-Column Workspace — Floor plan stays sticky while findings scroll */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
        {/* Left: Interactive Floor Plan Blueprint (8 cols, sticky on desktop) */}
        <div className="lg:col-span-8 lg:sticky lg:top-[72px] space-y-3">
          <div className="rounded-lg studio-panel overflow-hidden relative">
            {/* Subtle measurement status banner + revision pills */}
            <div className="px-4 py-2 border-b border-[#1E2025] bg-[#101216] flex flex-wrap items-center justify-between gap-2 text-[11px]">
              <div className="flex flex-wrap items-center gap-2 text-[#8C8F96]">
                <span
                  className={`w-1.5 h-1.5 rounded-full ${
                    data.has_measurement ? 'bg-[#4ADE80]' : 'bg-[#E5A93C]'
                  }`}
                />
                {data.has_measurement ? (
                  <span>
                    Anchored to{' '}
                    <span className="text-[#ECEAE4] font-medium">{data.selected_measurement}</span>
                  </span>
                ) : (
                  <span>
                    Geometric preview — capture or select a measurement to match real echoes &amp; ringing
                  </span>
                )}
                {(data.revisions?.length || 0) > 1 && (
                  <div className="flex items-center gap-1 ml-1">
                    {data.revisions!.map((rev) => {
                      const active = rev.name === data.selected_measurement
                      return (
                        <button
                          key={rev.name}
                          title={rev.note || rev.date || rev.name}
                          onClick={() =>
                            loadRoom({
                              profile: selectedProfile || undefined,
                              measurement: rev.name,
                              compare: rev.parent && rev.parent !== rev.name ? rev.parent : compareMeasurement,
                            })
                          }
                          className={`px-1.5 py-0.5 rounded text-[10px] font-mono-tech border transition cursor-pointer ${
                            active
                              ? 'bg-[#D4A359]/20 border-[#D4A359]/60 text-[#E6BC78]'
                              : 'bg-[#15171C] border-[#262932] text-[#8C8F96] hover:text-[#ECEAE4]'
                          }`}
                        >
                          v{rev.version}
                        </button>
                      )
                    })}
                  </div>
                )}
              </div>
              <div className="text-[10px] text-[#666A73]">
                Drag or use arrow keys (Shift = 10×) · Click any wall length to type exact {unit}
              </div>
            </div>

            {/* Interactive SVG Canvas */}
            <div className="relative bg-[#090A0D] select-none">
              <svg
                ref={svgRef}
                viewBox={`${view.vx} ${view.vy} ${view.vw} ${view.vh}`}
                className="w-full h-[520px] block touch-none"
                onPointerMove={handlePointerMove}
                onPointerUp={handlePointerUp}
                onPointerLeave={handlePointerUp}
                onClick={(e) => {
                  if (e.target === svgRef.current) setSelection(null)
                }}
              >
                <defs>
                  <pattern id="roomGridFine" width={50} height={50} patternUnits="userSpaceOnUse">
                    <path d="M 50 0 L 0 0 0 50" fill="none" stroke="#151820" strokeWidth="1.2" />
                  </pattern>
                  <pattern id="roomGridMajor" width={100} height={100} patternUnits="userSpaceOnUse">
                    <rect width={100} height={100} fill="url(#roomGridFine)" />
                    <path d="M 100 0 L 0 0 0 100" fill="none" stroke="#1D212C" strokeWidth="1.8" />
                  </pattern>
                  <clipPath id="roomPolyClip">
                    <polygon points={room.polygon.map((p) => `${p[0] * S},${p[1] * S}`).join(' ')} />
                  </clipPath>
                </defs>

                {/* Architectural grid */}
                <rect
                  x={view.vx}
                  y={view.vy}
                  width={view.vw}
                  height={view.vh}
                  fill="url(#roomGridMajor)"
                  onClick={() => setSelection(null)}
                />

                {/* Room interior fill */}
                <polygon
                  points={room.polygon.map((p) => `${p[0] * S},${p[1] * S}`).join(' ')}
                  fill="#101319"
                  onClick={() => setSelection(null)}
                />

                {/* 2D Bass Mode Pressure Heatmap (respects room polygon & oven cutout) */}
                {activeMode && (
                  <g clipPath="url(#roomPolyClip)" opacity="0.92" pointerEvents="none">
                    {activeMode.grid.values.map((val, idx) => {
                      if (val < 0) return null
                      const ix = idx % activeMode.grid.nx
                      const iy = Math.floor(idx / activeMode.grid.nx)
                      return (
                        <rect
                          key={idx}
                          x={(activeMode.grid.x0 + ix * activeMode.grid.hx) * S}
                          y={(activeMode.grid.y0 + iy * activeMode.grid.hy) * S}
                          width={activeMode.grid.hx * S + 0.5}
                          height={activeMode.grid.hy * S + 0.5}
                          fill={heatColor(val)}
                        />
                      )
                    })}
                  </g>
                )}

                {/* Floor-level rugs rendered underneath furniture & speakers */}
                {room.objects
                  .filter((o) => o.kind === 'rug' || o.height_m <= 0.08)
                  .map((ob) => {
                    const isSel = selection?.type === 'object' && selection.id === ob.id
                    return (
                      <g
                        key={ob.id}
                        transform={`translate(${ob.x * S} ${ob.y * S}) rotate(${ob.rotation_deg})`}
                        className="cursor-move"
                        onPointerDown={(e) => {
                          e.stopPropagation()
                          dragStartRoomRef.current = latestRoomRef.current
                            ? JSON.parse(JSON.stringify(latestRoomRef.current))
                            : null
                          const [wx, wy] = clientToWorld(e.clientX, e.clientY)
                          setSelection({ type: 'object', id: ob.id })
                          dragRef.current = { type: 'object', id: ob.id, ox: wx - ob.x, oy: wy - ob.y }
                        }}
                      >
                        <rect
                          x={(-ob.width_m * S) / 2}
                          y={(-ob.depth_m * S) / 2}
                          width={ob.width_m * S}
                          height={ob.depth_m * S}
                          rx="6"
                          fill="#1B2A25"
                          fillOpacity="0.45"
                          stroke={isSel ? '#E6BC78' : '#3B6E5C'}
                          strokeWidth={isSel ? 3.5 : 2}
                          strokeDasharray="8 5"
                        />
                        <text
                          y="4"
                          textAnchor="middle"
                          fontSize="14"
                          fill="#7FB9A3"
                          className="pointer-events-none"
                        >
                          {ob.label}
                        </text>
                      </g>
                    )
                  })}

                {/* Room Walls + Openings + Length Labels */}
                {room.polygon.map((_, ei) => {
                  const { a, b, len, tx, ty, nx, ny, mid } = edgeGeom(room.polygon, ei)
                  const wMeta = room.walls.find((w) => w.edge === ei)
                  const mat = wMeta?.material || 'hard'
                  const isSel = selection?.type === 'wall' && selection.edge === ei
                  const strokeCol = isSel
                    ? '#E6BC78'
                    : mat === 'open'
                    ? '#3F4451'
                    : mat === 'drywall'
                    ? '#A8926E'
                    : mat === 'window'
                    ? '#60A5FA'
                    : mat === 'absorptive'
                    ? '#4ADE80'
                    : '#5A6070'
                  const lblX = (mid[0] - nx * 0.28) * S
                  const lblY = (mid[1] - ny * 0.28) * S

                  return (
                    <g key={`wall_${ei}`}>
                      {/* Wide invisible hit target for easy dragging/clicking */}
                      <line
                        x1={a[0] * S}
                        y1={a[1] * S}
                        x2={b[0] * S}
                        y2={b[1] * S}
                        stroke="transparent"
                        strokeWidth="22"
                        className="cursor-grab"
                        onPointerDown={(e) => {
                          e.stopPropagation()
                          dragStartRoomRef.current = latestRoomRef.current
                            ? JSON.parse(JSON.stringify(latestRoomRef.current))
                            : null
                          setSelection({ type: 'wall', edge: ei })
                          dragRef.current = {
                            type: 'wall',
                            edge: ei,
                            startMouse: clientToWorld(e.clientX, e.clientY),
                            startPoly: room.polygon.map((p) => [...p] as [number, number]),
                          }
                        }}
                      />
                      {/* Visible wall line */}
                      <line
                        x1={a[0] * S}
                        y1={a[1] * S}
                        x2={b[0] * S}
                        y2={b[1] * S}
                        stroke={strokeCol}
                        strokeWidth={isSel ? 8 : 5.5}
                        strokeDasharray={mat === 'open' ? '14 10' : undefined}
                        strokeLinecap="round"
                        pointerEvents="none"
                      />
                      {/* Openings along this wall (draggable along wall without moving wall) */}
                      {(wMeta?.openings || []).map((op) => {
                        const s0 = Math.min(len, Math.max(0, op.offset_m))
                        const s1 = Math.min(len, s0 + op.width_m)
                        const ox1 = (a[0] + s0 * tx) * S
                        const oy1 = (a[1] + s0 * ty) * S
                        const ox2 = (a[0] + s1 * tx) * S
                        const oy2 = (a[1] + s1 * ty) * S
                        const opCol =
                          op.type === 'window' ? '#60A5FA' : op.type === 'door' ? '#E5A93C' : '#94A3B8'
                        return (
                          <g key={op.id}>
                            <line
                              x1={ox1}
                              y1={oy1}
                              x2={ox2}
                              y2={oy2}
                              stroke="transparent"
                              strokeWidth="26"
                              className="cursor-grab"
                              onPointerDown={(e) => {
                                e.stopPropagation()
                                dragStartRoomRef.current = latestRoomRef.current
                                  ? JSON.parse(JSON.stringify(latestRoomRef.current))
                                  : null
                                setSelection({ type: 'wall', edge: ei })
                                const [wx, wy] = clientToWorld(e.clientX, e.clientY)
                                const startProj = (wx - a[0]) * tx + (wy - a[1]) * ty
                                dragRef.current = {
                                  type: 'opening',
                                  edge: ei,
                                  openingId: op.id,
                                  startOffset: op.offset_m,
                                  startProj,
                                }
                              }}
                            />
                            <line
                              x1={ox1}
                              y1={oy1}
                              x2={ox2}
                              y2={oy2}
                              stroke={op.type === 'open' ? '#090A0D' : opCol}
                              strokeWidth={isSel ? 11 : 9}
                              strokeDasharray={op.type === 'open' ? '8 8' : undefined}
                              pointerEvents="none"
                            />
                            {isSel && (
                              <>
                                <circle cx={ox1} cy={oy1} r="4.5" fill={opCol} pointerEvents="none" />
                                <circle cx={ox2} cy={oy2} r="4.5" fill={opCol} pointerEvents="none" />
                              </>
                            )}
                          </g>
                        )
                      })}
                      {/* Midpoint split button when wall is selected and Custom shape is enabled */}
                      {isSel && customShape && (
                        <g
                          transform={`translate(${mid[0] * S} ${mid[1] * S})`}
                          className="cursor-pointer"
                          onClick={(e) => {
                            e.stopPropagation()
                            splitWall(ei)
                          }}
                        >
                          <circle r="11" fill="#181B22" stroke="#E6BC78" strokeWidth="2" />
                          <text
                            y="4.5"
                            textAnchor="middle"
                            fontSize="14"
                            fill="#E6BC78"
                            fontWeight="700"
                          >
                            +
                          </text>
                        </g>
                      )}
                      {/* Clickable tape-measure length badge */}
                      <g
                        transform={`translate(${lblX} ${lblY})`}
                        className="cursor-pointer"
                        onClick={(e) => {
                          e.stopPropagation()
                          setEditingWallLen({ edge: ei, value: String(mToUnit(len, unit)) })
                        }}
                      >
                        <rect
                          x="-38"
                          y="-12"
                          width="76"
                          height="24"
                          rx="5"
                          fill="#12141A"
                          stroke={isSel ? '#D4A359' : '#262A35'}
                          strokeWidth="1.5"
                        />
                        <text
                          y="4.5"
                          textAnchor="middle"
                          fontSize="12.5"
                          fill={isSel ? '#E6BC78' : '#A0A4AE'}
                          fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                        >
                          {formatLen(len, unit)}
                        </text>
                      </g>
                    </g>
                  )
                })}

                {/* Furniture & Architectural Pieces (non-rugs) */}
                {room.objects
                  .filter((o) => o.kind !== 'rug' && o.height_m > 0.08)
                  .map((ob) => {
                    const isSel = selection?.type === 'object' && selection.id === ob.id
                    const isSpotlight = spotlightRec?.zone?.object_id === ob.id
                    const fillCol =
                      ob.role === 'absorptive'
                        ? '#1C2C26'
                        : ob.role === 'diffusive'
                        ? '#232433'
                        : '#25211D'
                    const strokeCol = isSpotlight
                      ? '#E06C65'
                      : isSel
                      ? '#E6BC78'
                      : ob.role === 'absorptive'
                      ? '#4E8D75'
                      : ob.role === 'diffusive'
                      ? '#7A82B8'
                      : '#8B765B'
                    return (
                      <g
                        key={ob.id}
                        transform={`translate(${ob.x * S} ${ob.y * S}) rotate(${ob.rotation_deg})`}
                        className="cursor-move"
                        onPointerDown={(e) => {
                          e.stopPropagation()
                          dragStartRoomRef.current = latestRoomRef.current
                            ? JSON.parse(JSON.stringify(latestRoomRef.current))
                            : null
                          const [wx, wy] = clientToWorld(e.clientX, e.clientY)
                          setSelection({ type: 'object', id: ob.id })
                          dragRef.current = { type: 'object', id: ob.id, ox: wx - ob.x, oy: wy - ob.y }
                        }}
                      >
                        {ob.shape === 'circle' ? (
                          <>
                            <circle
                              r={(ob.width_m * S) / 2}
                              fill={fillCol}
                              stroke={strokeCol}
                              strokeWidth={isSel || isSpotlight ? 4.5 : 2.8}
                            />
                            {/* Inner architectural ring for round oven / column */}
                            <circle
                              r={ob.width_m * S * 0.36}
                              fill="none"
                              stroke={strokeCol}
                              strokeOpacity="0.45"
                              strokeWidth="1.5"
                              strokeDasharray={ob.floor_to_ceiling ? undefined : '6 4'}
                            />
                          </>
                        ) : (
                          <rect
                            x={(-ob.width_m * S) / 2}
                            y={(-ob.depth_m * S) / 2}
                            width={ob.width_m * S}
                            height={ob.depth_m * S}
                            rx="5"
                            fill={fillCol}
                            stroke={strokeCol}
                            strokeWidth={isSel || isSpotlight ? 4.5 : 2.8}
                          />
                        )}
                        <text
                          y="4.5"
                          textAnchor="middle"
                          fontSize="12.5"
                          fill="#D8D6D0"
                          className="pointer-events-none"
                        >
                          {ob.label}
                        </text>
                      </g>
                    )
                  })}

                {/* Measurement Reflection Ellipses & Distance Arc (above furniture) */}
                {showEllipses &&
                  data.ellipses.map((el, i) => (
                    <ellipse
                      key={`el_${i}`}
                      cx={el.cx * S}
                      cy={el.cy * S}
                      rx={el.rx * S}
                      ry={el.ry * S}
                      transform={`rotate(${el.angle_deg} ${el.cx * S} ${el.cy * S})`}
                      fill="none"
                      stroke="#60A5FA"
                      strokeOpacity="0.4"
                      strokeWidth="2.2"
                      strokeDasharray="8 6"
                      pointerEvents="none"
                    />
                  ))}

                {selectedSpeakerCheck?.measured_m && (
                  <circle
                    cx={room.seat.x * S}
                    cy={room.seat.y * S}
                    r={selectedSpeakerCheck.measured_m * S}
                    fill="none"
                    stroke="#4ADE80"
                    strokeOpacity="0.45"
                    strokeWidth="2"
                    strokeDasharray="10 8"
                    pointerEvents="none"
                  />
                )}

                {/* Reflection Bounce Rays (above walls & furniture so never hidden) */}
                {visibleReflections.map((r, i) => {
                  const sp = room.speakers[r.speaker]
                  if (!sp) return null
                  const col = r.measured ? '#E6BC78' : '#60A5FA'
                  return (
                    <g key={`ray_${i}`} pointerEvents="none">
                      <line
                        x1={sp.x * S}
                        y1={sp.y * S}
                        x2={r.hit[0] * S}
                        y2={r.hit[1] * S}
                        stroke={col}
                        strokeWidth="2.8"
                        strokeOpacity="0.88"
                        strokeDasharray="7 5"
                      />
                      <line
                        x1={r.hit[0] * S}
                        y1={r.hit[1] * S}
                        x2={room.seat.x * S}
                        y2={room.seat.y * S}
                        stroke={col}
                        strokeWidth="2.8"
                        strokeOpacity="0.88"
                      />
                      <circle cx={r.hit[0] * S} cy={r.hit[1] * S} r="7.5" fill={col} />
                    </g>
                  )
                })}

                {/* Resolved spots from Before/After comparison (green checkmarks on floor plan) */}
                {showImpact &&
                  (data.comparison?.resolved || []).map((res) => {
                    const pt = res.zone?.hit || res.zone?.points?.[0]
                    if (!pt) return null
                    return (
                      <g key={res.id} transform={`translate(${pt[0] * S} ${pt[1] * S})`} pointerEvents="none">
                        <circle r="20" fill="#4ADE80" fillOpacity="0.22" stroke="#4ADE80" strokeWidth="2.5" />
                        <circle r="11" fill="#4ADE80" />
                        <text y="4.5" textAnchor="middle" fontSize="13" fontWeight="700" fill="#0C0D0F">
                          ✓
                        </text>
                      </g>
                    )
                  })}

                {/* Impact Zones Overlay (numbered 1, 2, 3...) */}
                {showImpact &&
                  data.recommendations.map((rec) => {
                    const isSpot = spotlightRec?.id === rec.id
                    const st = severityStyle(rec.severity)
                    const z = rec.zone
                    if (z.kind === 'corners' && z.points?.length) {
                      return (
                        <g
                          key={rec.id}
                          className="cursor-pointer"
                          onClick={(e) => {
                            e.stopPropagation()
                            setActiveRecId(activeRecId === rec.id ? null : rec.id)
                          }}
                        >
                          {z.points.map((pt, ci) => (
                            <g key={ci} transform={`translate(${pt[0] * S} ${pt[1] * S})`}>
                              <circle
                                r={isSpot ? 28 : 21}
                                fill={st.dot}
                                fillOpacity={isSpot ? 0.32 : 0.18}
                                stroke={st.dot}
                                strokeWidth={isSpot ? 3.5 : 2}
                              />
                              {ci === 0 && (
                                <text
                                  y="5.5"
                                  textAnchor="middle"
                                  fontSize="15"
                                  fontWeight="700"
                                  fill="#FFFFFF"
                                >
                                  {rec.rank}
                                </text>
                              )}
                            </g>
                          ))}
                        </g>
                      )
                    }
                    if (z.hit) {
                      return (
                        <g
                          key={rec.id}
                          transform={`translate(${z.hit[0] * S} ${z.hit[1] * S})`}
                          className="cursor-pointer"
                          onClick={(e) => {
                            e.stopPropagation()
                            setActiveRecId(activeRecId === rec.id ? null : rec.id)
                          }}
                        >
                          <circle
                            r={isSpot ? 26 : 19}
                            fill={st.dot}
                            fillOpacity={isSpot ? 0.35 : 0.22}
                            stroke={st.dot}
                            strokeWidth={isSpot ? 4 : 2.5}
                          />
                          <circle r="12" fill={st.dot} />
                          <text
                            y="4.8"
                            textAnchor="middle"
                            fontSize="14"
                            fontWeight="700"
                            fill="#0C0D0F"
                          >
                            {rec.rank}
                          </text>
                        </g>
                      )
                    }
                    return null
                  })}

                {/* Room Corners (Draggable) */}
                {room.polygon.map((pt, idx) => (
                  <g
                    key={`v_${idx}`}
                    transform={`translate(${pt[0] * S} ${pt[1] * S})`}
                    className="cursor-move"
                    onPointerDown={(e) => {
                      e.stopPropagation()
                      dragStartRoomRef.current = latestRoomRef.current
                        ? JSON.parse(JSON.stringify(latestRoomRef.current))
                        : null
                      dragRef.current = { type: 'vertex', index: idx }
                    }}
                    onContextMenu={(e) => {
                      e.preventDefault()
                      if (customShape) removeCorner(idx)
                    }}
                  >
                    <circle r="12" fill="transparent" />
                    <circle r="6.5" fill="#181B22" stroke="#9A9FA8" strokeWidth="2.2" />
                  </g>
                ))}

                {/* Secondary Measurement Spots (2..5) when multi-position capture exists */}
                {(data.n_seats || 1) > 1 &&
                  (
                    [
                      { id: 2, dx: -0.42, dy: -0.18 },
                      { id: 3, dx: 0.42, dy: -0.18 },
                      { id: 4, dx: -0.32, dy: 0.36 },
                      { id: 5, dx: 0.32, dy: 0.36 },
                    ] as const
                  )
                    .slice(0, Math.min(4, (data.n_seats || 1) - 1))
                    .map((pt) => (
                      <g
                        key={`mic_${pt.id}`}
                        transform={`translate(${(room.seat.x + pt.dx) * S} ${(room.seat.y + pt.dy) * S})`}
                        pointerEvents="none"
                      >
                        <circle
                          r="13"
                          fill="#121A24"
                          fillOpacity="0.7"
                          stroke="#60A5FA"
                          strokeOpacity="0.55"
                          strokeWidth="1.6"
                          strokeDasharray="4 3"
                        />
                        <text y="4" textAnchor="middle" fontSize="10.5" fontWeight="600" fill="#93C5FD">
                          {pt.id}
                        </text>
                      </g>
                    ))}

                {/* Primary Measurement Spot (Mic Position 1 / Main Listening Position) */}
                <g
                  transform={`translate(${room.seat.x * S} ${room.seat.y * S})`}
                  className="cursor-move"
                  onPointerDown={(e) => {
                    e.stopPropagation()
                    dragStartRoomRef.current = latestRoomRef.current
                      ? JSON.parse(JSON.stringify(latestRoomRef.current))
                      : null
                    setSelection({ type: 'seat' })
                    dragRef.current = { type: 'seat' }
                  }}
                >
                  <circle
                    r="23"
                    fill="#16202C"
                    stroke={selection?.type === 'seat' ? '#E6BC78' : '#60A5FA'}
                    strokeWidth={selection?.type === 'seat' ? 4 : 2.8}
                  />
                  <text
                    y="4.5"
                    textAnchor="middle"
                    fontSize="11.5"
                    fontWeight="700"
                    fill="#DCEAFE"
                    className="pointer-events-none"
                  >
                    MIC 1
                  </text>
                </g>

                {/* Active Profile Speakers */}
                {activeSpeakers.map((spk) => {
                  const pos = room.speakers[spk.label]
                  if (!pos) return null
                  const isSel = selection?.type === 'speaker' && selection.label === spk.label
                  const isSub = spk.role === 'sub'
                  return (
                    <g
                      key={spk.label}
                      transform={`translate(${pos.x * S} ${pos.y * S})`}
                      className="cursor-move"
                      onPointerDown={(e) => {
                        e.stopPropagation()
                        dragStartRoomRef.current = latestRoomRef.current
                          ? JSON.parse(JSON.stringify(latestRoomRef.current))
                          : null
                        setSelection({ type: 'speaker', label: spk.label })
                        dragRef.current = { type: 'speaker', label: spk.label }
                      }}
                    >
                      <rect
                        x={isSub ? -20 : -18}
                        y={isSub ? -20 : -16}
                        width={isSub ? 40 : 36}
                        height={isSub ? 40 : 32}
                        rx="6"
                        fill={isSub ? '#231C14' : '#1B1D24'}
                        stroke={isSel ? '#FFFFFF' : isSub ? '#E5A93C' : '#D4A359'}
                        strokeWidth={isSel ? 4 : 2.8}
                      />
                      <text
                        y="4.8"
                        textAnchor="middle"
                        fontSize="13"
                        fontWeight="700"
                        fill={isSub ? '#F2C97D' : '#ECEAE4'}
                        className="pointer-events-none"
                      >
                        {spk.label}
                      </text>
                    </g>
                  )
                })}

                {/* Live Tape-Measure Witness Lines — ALWAYS on top of all pieces, speakers & badges */}
                {selectedPoint &&
                  witnesses.map((w) => {
                    const mx = (selectedPoint.x + w.foot[0]) * 0.5 * S
                    const my = (selectedPoint.y + w.foot[1]) * 0.5 * S
                    return (
                      <g key={`wit_${w.edge}`} pointerEvents="none">
                        <line
                          x1={selectedPoint.x * S}
                          y1={selectedPoint.y * S}
                          x2={w.foot[0] * S}
                          y2={w.foot[1] * S}
                          stroke="#E6BC78"
                          strokeWidth="2.2"
                          strokeDasharray="6 5"
                          strokeOpacity="0.92"
                        />
                        <circle cx={w.foot[0] * S} cy={w.foot[1] * S} r="4.5" fill="#E6BC78" />
                        <rect
                          x={mx - 34}
                          y={my - 11}
                          width="68"
                          height="22"
                          rx="4"
                          fill="#101218"
                          stroke="#E6BC78"
                          strokeWidth="1.5"
                        />
                        <text
                          x={mx}
                          y={my + 4.2}
                          textAnchor="middle"
                          fontSize="11.5"
                          fontWeight="600"
                          fill="#E6BC78"
                          fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                        >
                          {formatLen(w.dist_m, unit)}
                        </text>
                      </g>
                    )
                  })}
              </svg>

              {/* Inline Wall Length Editor Popover */}
              {editingWallLen && (
                <div className="absolute top-3 left-1/2 -translate-x-1/2 bg-[#14161B] border border-[#D4A359] rounded-md px-3 py-2 shadow-2xl flex items-center gap-2 z-20">
                  <span className="text-[11px] text-[#A0A4AE]">
                    {wallLabel(room.polygon, editingWallLen.edge)} length ({unit}):
                  </span>
                  <input
                    autoFocus
                    value={editingWallLen.value}
                    onChange={(e) => setEditingWallLen({ ...editingWallLen, value: e.target.value })}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') applyWallLength(editingWallLen.edge, editingWallLen.value)
                      if (e.key === 'Escape') setEditingWallLen(null)
                    }}
                    className="w-20 bg-[#0B0C0E] border border-[#2A2E38] rounded px-2 py-1 text-xs font-mono-tech text-[#ECEAE4] focus:outline-none focus:border-[#D4A359]"
                  />
                  <button
                    onClick={() => applyWallLength(editingWallLen.edge, editingWallLen.value)}
                    className="px-2.5 py-1 rounded bg-[#D4A359] text-[#0C0D0F] text-[11px] font-semibold cursor-pointer"
                  >
                    Set
                  </button>
                  <button
                    onClick={() => setEditingWallLen(null)}
                    className="px-2 py-1 text-[11px] text-[#8C8F96] hover:text-[#ECEAE4] cursor-pointer"
                  >
                    Cancel
                  </button>
                </div>
              )}

              {/* Bottom-Left Overlay Toggles */}
              <div className="px-4 py-2.5 border-t border-[#1E2025] bg-[#101216] flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-1.5">
                  <Layers className="w-3.5 h-3.5 text-[#7C8089] mr-1" />
                  {[
                    { label: 'Impact Zones', active: showImpact, toggle: () => setShowImpact((v) => !v) },
                    { label: 'Reflections', active: showReflections, toggle: () => setShowReflections((v) => !v) },
                    { label: 'Bass Modes', active: showModes, toggle: () => setShowModes((v) => !v) },
                    {
                      label: 'Measured Ellipses',
                      active: showEllipses,
                      toggle: () => setShowEllipses((v) => !v),
                      disabled: data.ellipses.length === 0,
                    },
                  ].map((btn) => (
                    <button
                      key={btn.label}
                      disabled={btn.disabled}
                      onClick={btn.toggle}
                      className={`px-2.5 py-1 rounded text-[11px] border transition cursor-pointer disabled:opacity-35 disabled:cursor-not-allowed ${
                        btn.active
                          ? 'bg-[#D4A359]/15 border-[#D4A359]/60 text-[#E6BC78]'
                          : 'bg-[#15171C] border-[#242730] text-[#8C8F96] hover:text-[#ECEAE4]'
                      }`}
                    >
                      {btn.label}
                    </button>
                  ))}
                </div>

                {/* Mode frequency selector when Bass Modes are visible */}
                {activeMode && data.modes.length > 0 && (
                  <div className="flex items-center gap-1.5 text-[11px]">
                    <span className="text-[#7C8089]">Mode:</span>
                    <select
                      value={data.modes.indexOf(activeMode)}
                      onChange={(e) => {
                        setShowModes(true)
                        setActiveRecId(null)
                        setSelectedModeIdx(Number(e.target.value))
                      }}
                      className="bg-[#0B0C0E] border border-[#262932] rounded px-2 py-0.5 text-[11px] font-mono-tech text-[#E6BC78]"
                    >
                      {data.modes.map((m, i) => (
                        <option key={i} value={i}>
                          {m.freq_hz.toFixed(0)} Hz
                          {m.measured_ringing
                            ? ` · rings ${Math.round(m.measured_ringing.decay_ms)} ms`
                            : m.measured_peak
                            ? ` · +${m.measured_peak.excess_db.toFixed(0)} dB`
                            : ''}
                        </option>
                      ))}
                    </select>
                  </div>
                )}
              </div>
            </div>
          </div>

          {/* Tape-Measure Precision Inspector Strip (for selected speaker / seat / object / wall) */}
          {selection && (
            <div className="rounded-lg studio-panel px-4 py-3 space-y-2.5">
              {selection.type === 'wall' ? (
                <WallInspector
                  room={room}
                  edge={selection.edge}
                  unit={unit}
                  customShape={customShape}
                  onUpdateWall={(fn) => updateWallMeta(selection.edge, fn)}
                  onSplit={() => splitWall(selection.edge)}
                />
              ) : (
                <ItemPrecisionInspector
                  room={room}
                  selection={selection}
                  unit={unit}
                  witnesses={witnesses}
                  speakerCheck={selectedSpeakerCheck}
                  onMoveFromWall={moveSelectedFromWall}
                  onUpdateRoom={(next) => commitRoom(next)}
                  onUpdateObject={updateObject}
                  onDeleteObject={deleteObject}
                />
              )}
            </div>
          )}
        </div>

        {/* Right: Ranked "Where to Dampen" Panel (4 cols, independently scrollable on desktop) */}
        <div className="lg:col-span-4 lg:max-h-[calc(100vh-148px)] lg:overflow-y-auto lg:pr-1 space-y-3">
          {data.comparison && (
            <div className="rounded-lg border border-[#4ADE80]/35 bg-[#4ADE80]/10 px-3.5 py-2.5 space-y-1">
              <div className="flex items-center justify-between text-[10px] uppercase tracking-wider text-[#4ADE80] font-semibold">
                <span>Before → After vs {data.comparison.baseline_name}</span>
                <button
                  onClick={() => handleCompareChange('')}
                  className="text-[#8C8F96] hover:text-[#ECEAE4] cursor-pointer"
                >
                  Clear
                </button>
              </div>
              <div className="text-xs text-[#ECEAE4] font-medium">{data.comparison.headline}</div>
            </div>
          )}

          <div className="rounded-lg studio-panel p-3.5 space-y-2.5">
            <div className="flex items-center justify-between">
              <div>
                <div className="text-[11px] font-semibold uppercase tracking-[0.14em] text-[#E6BC78] flex items-center gap-1.5">
                  <Sparkles className="w-3.5 h-3.5" />
                  Where Dampening Helps Most
                </div>
                <div className="text-[11px] text-[#7C8089] mt-0.5">
                  Hover or click a spot to highlight it on your floor plan
                </div>
              </div>
            </div>

            {data.recommendations.length === 0 ? (
              <div className="rounded-md bg-[#13151B] border border-[#22252E] p-3 text-xs text-[#8C8F96]">
                No major physical reflection or modal issues detected for this layout.
              </div>
            ) : (
              <div className="space-y-2">
                {data.recommendations.map((rec) => {
                  const st = severityStyle(rec.severity)
                  const isActive = activeRecId === rec.id
                  const delta = rec.delta
                  return (
                    <div
                      key={rec.id}
                      onMouseEnter={() => setHoveredRecId(rec.id)}
                      onMouseLeave={() => setHoveredRecId(null)}
                      onClick={() => setActiveRecId(isActive ? null : rec.id)}
                      className={`rounded-md p-2.5 border transition cursor-pointer ${
                        isActive
                          ? 'bg-[#1A1D25] border-[#D4A359]/70 shadow-[0_0_0_1px_rgba(212,163,89,0.2)]'
                          : 'bg-[#12141A] border-[#22252E] hover:border-[#343846]'
                      }`}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <span
                            className="w-5 h-5 rounded-full text-[11px] font-bold flex items-center justify-center shrink-0 text-[#0C0D0F]"
                            style={{ backgroundColor: st.dot }}
                          >
                            {rec.rank}
                          </span>
                          <div className="text-xs font-semibold text-[#ECEAE4] leading-snug">
                            {rec.title}
                          </div>
                        </div>
                        <span
                          className={`text-[9px] uppercase tracking-wider px-1.5 py-0.5 rounded border shrink-0 ${st.badge}`}
                        >
                          {rec.category}
                        </span>
                      </div>

                      <div className="mt-1.5 pl-7 space-y-1 text-[11px]">
                        <div className="text-[#C8C6BE] font-mono-tech text-[10.5px]">{rec.proof}</div>
                        {delta && (
                          <div
                            className={`inline-block font-mono-tech text-[10px] px-1.5 py-0.5 rounded border ${
                              delta.status === 'improved'
                                ? 'bg-[#4ADE80]/15 border-[#4ADE80]/40 text-[#4ADE80]'
                                : delta.status === 'worse'
                                ? 'bg-[#E06C65]/15 border-[#E06C65]/40 text-[#F28B82]'
                                : 'bg-[#1B1E26] border-[#2C303A] text-[#9A9DA6]'
                            }`}
                          >
                            {delta.summary}
                          </div>
                        )}
                        <div className="text-[#E6BC78]">
                          <span className="text-[#7C8089]">Treat: </span>
                          {rec.treatment}
                        </div>
                        <div className="text-[#7C8089] leading-snug">{rec.why_not_dsp}</div>
                      </div>
                    </div>
                  )
                })}

                {(data.comparison?.resolved || []).map((res) => (
                  <div
                    key={res.id}
                    className="rounded-md p-2.5 border border-[#4ADE80]/35 bg-[#4ADE80]/8 space-y-1"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="w-5 h-5 rounded-full bg-[#4ADE80] text-[#0C0D0F] text-[11px] font-bold flex items-center justify-center shrink-0">
                          ✓
                        </span>
                        <div className="text-xs font-semibold text-[#ECEAE4]">{res.title}</div>
                      </div>
                      <span className="text-[9px] uppercase tracking-wider px-1.5 py-0.5 rounded border border-[#4ADE80]/40 text-[#4ADE80]">
                        resolved
                      </span>
                    </div>
                    <div className="pl-7 text-[10.5px] font-mono-tech text-[#8C8F96]">
                      Was: {res.before_proof}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Measurement-Assisted Speaker Distance Check */}
          {data.speaker_checks.length > 0 && (
            <div className="rounded-lg studio-panel overflow-hidden">
              <button
                onClick={() => setChecksOpen((v) => !v)}
                className="w-full px-4 py-2.5 flex items-center justify-between text-xs text-[#A0A4AE] hover:text-[#ECEAE4] cursor-pointer"
              >
                <span className="flex items-center gap-2 font-medium">
                  <Volume2 className="w-3.5 h-3.5 text-[#D4A359]" />
                  Speaker Distance Check ({data.speaker_checks.length})
                </span>
                {checksOpen ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
              </button>
              {checksOpen && (
                <div className="px-4 pb-3 space-y-1.5 border-t border-[#1E2025] pt-2.5">
                  {data.speaker_checks.map((sc) => {
                    const diffOk = sc.diff_m === null || Math.abs(sc.diff_m) <= 0.15
                    return (
                      <div
                        key={sc.label}
                        className="flex items-center justify-between text-[11px] font-mono-tech"
                      >
                        <span className="text-[#ECEAE4] font-semibold w-10">{sc.label}</span>
                        <span className="text-[#9A9DA6]">Drawn {formatLen(sc.drawn_m, unit)}</span>
                        {sc.measured_m !== null ? (
                          <span className={diffOk ? 'text-[#4ADE80]' : 'text-[#E5A93C]'}>
                            Mic {formatLen(sc.measured_m, unit)}
                          </span>
                        ) : sc.measured_rel_m !== null ? (
                          <span className={diffOk ? 'text-[#4ADE80]' : 'text-[#E5A93C]'}>
                            Δ {sc.diff_m !== null && sc.diff_m >= 0 ? '+' : ''}
                            {sc.diff_m !== null ? formatLen(sc.diff_m, unit) : '—'}
                          </span>
                        ) : (
                          <span className="text-[#666A73]">No mic dist</span>
                        )}
                      </div>
                    )
                  })}
                </div>
              )}
            </div>
          )}

          {/* Handled by DSP Summary */}
          {data.dsp_handled.length > 0 && (
            <div className="rounded-lg studio-panel overflow-hidden">
              <button
                onClick={() => setDspOpen((v) => !v)}
                className="w-full px-4 py-2.5 flex items-center justify-between text-xs text-[#A0A4AE] hover:text-[#ECEAE4] cursor-pointer"
              >
                <span className="flex items-center gap-2 font-medium">
                  <Sliders className="w-3.5 h-3.5 text-[#4ADE80]" />
                  Already Handled by DSP ({data.dsp_handled.length})
                </span>
                {dspOpen ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
              </button>
              {dspOpen && (
                <div className="px-4 pb-3 space-y-2 border-t border-[#1E2025] pt-2.5">
                  {data.dsp_handled.map((d) => (
                    <div key={d.key} className="text-[11px]">
                      <div className="text-[#ECEAE4] font-medium">{d.title}</div>
                      <div className="text-[#7C8089]">{d.note}</div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

// ---- Precision Inspector Sub-Components -------------------------------------

function NumericTapeField({
  label,
  valueM,
  unit,
  onCommit,
}: {
  label: string
  valueM: number
  unit: RoomUnit
  onCommit: (raw: string) => void
}) {
  const [val, setVal] = useState(String(mToUnit(valueM, unit)))
  useEffect(() => {
    setVal(String(mToUnit(valueM, unit)))
  }, [valueM, unit])
  const commitIfChanged = () => {
    if (val.trim() !== String(mToUnit(valueM, unit))) onCommit(val)
  }
  return (
    <label className="flex flex-col gap-1">
      <span className="text-[10px] uppercase tracking-wider text-[#7C8089]">{label}</span>
      <div className="flex items-center gap-1">
        <input
          value={val}
          onChange={(e) => setVal(e.target.value)}
          onBlur={commitIfChanged}
          onKeyDown={(e) => e.key === 'Enter' && commitIfChanged()}
          className="w-20 bg-[#0B0C0E] border border-[#262932] rounded px-2 py-1 text-xs font-mono-tech text-[#ECEAE4] focus:outline-none focus:border-[#D4A359]"
        />
        <span className="text-[10px] text-[#666A73] font-mono-tech">{unit}</span>
      </div>
    </label>
  )
}

function ItemPrecisionInspector({
  room,
  selection,
  unit,
  witnesses,
  speakerCheck,
  onMoveFromWall,
  onUpdateRoom,
  onUpdateObject,
  onDeleteObject,
}: {
  room: RoomModel
  selection: Exclude<Selection, null | { type: 'wall'; edge: number }>
  unit: RoomUnit
  witnesses: WallWitness[]
  speakerCheck: any
  onMoveFromWall: (w: WallWitness, raw: string) => void
  onUpdateRoom: (next: RoomModel) => void
  onUpdateObject: (id: string, patch: Partial<RoomObject>) => void
  onDeleteObject: (id: string) => void
}) {
  if (selection.type === 'object') {
    const ob = room.objects.find((o) => o.id === selection.id)
    if (!ob) return null
    return (
      <div className="space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <input
              value={ob.label}
              onChange={(e) => onUpdateObject(ob.id, { label: e.target.value })}
              className="bg-[#0B0C0E] border border-[#262932] rounded px-2 py-1 text-xs font-semibold text-[#ECEAE4] w-44 focus:outline-none focus:border-[#D4A359]"
            />
            <select
              value={ob.role}
              onChange={(e) => onUpdateObject(ob.id, { role: e.target.value as RoomObject['role'] })}
              className="bg-[#0B0C0E] border border-[#262932] rounded px-2 py-1 text-xs text-[#C8C6BE]"
            >
              <option value="reflective">Hard / Reflective</option>
              <option value="absorptive">Soft / Absorptive</option>
              <option value="diffusive">Diffusive (Bookshelf)</option>
            </select>
            <label className="inline-flex items-center gap-1.5 text-xs text-[#A0A4AE] cursor-pointer ml-1">
              <input
                type="checkbox"
                checked={ob.floor_to_ceiling}
                onChange={(e) => onUpdateObject(ob.id, { floor_to_ceiling: e.target.checked })}
                className="accent-[#D4A359]"
              />
              Floor-to-ceiling
            </label>
          </div>
          <button
            onClick={() => onDeleteObject(ob.id)}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded border border-[#E06C65]/40 text-[#F28B82] hover:bg-[#E06C65]/15 text-xs cursor-pointer"
          >
            <Trash2 className="w-3 h-3" />
            Remove
          </button>
        </div>

        <div className="flex flex-wrap items-end gap-4">
          {ob.shape === 'circle' ? (
            <NumericTapeField
              label="Diameter"
              valueM={ob.width_m}
              unit={unit}
              onCommit={(raw) => {
                const v = parseLenInput(raw, unit)
                if (v && v >= 0.1) onUpdateObject(ob.id, { width_m: v, depth_m: v })
              }}
            />
          ) : (
            <>
              <NumericTapeField
                label="Width"
                valueM={ob.width_m}
                unit={unit}
                onCommit={(raw) => {
                  const v = parseLenInput(raw, unit)
                  if (v && v >= 0.1) onUpdateObject(ob.id, { width_m: v })
                }}
              />
              <NumericTapeField
                label="Depth"
                valueM={ob.depth_m}
                unit={unit}
                onCommit={(raw) => {
                  const v = parseLenInput(raw, unit)
                  if (v && v >= 0.1) onUpdateObject(ob.id, { depth_m: v })
                }}
              />
            </>
          )}
          {!ob.floor_to_ceiling && (
            <NumericTapeField
              label="Height"
              valueM={ob.height_m}
              unit={unit}
              onCommit={(raw) => {
                const v = parseLenInput(raw, unit)
                if (v && v >= 0.01) onUpdateObject(ob.id, { height_m: v })
              }}
            />
          )}
          {ob.shape === 'rect' && (
            <label className="flex flex-col gap-1">
              <span className="text-[10px] uppercase tracking-wider text-[#7C8089]">Rotation</span>
              <div className="flex items-center gap-1">
                <input
                  type="number"
                  step={15}
                  value={Math.round(ob.rotation_deg)}
                  onChange={(e) => onUpdateObject(ob.id, { rotation_deg: Number(e.target.value) || 0 })}
                  className="w-16 bg-[#0B0C0E] border border-[#262932] rounded px-2 py-1 text-xs font-mono-tech text-[#ECEAE4]"
                />
                <span className="text-[10px] text-[#666A73]">°</span>
              </div>
            </label>
          )}
          {witnesses.map((w) => (
            <NumericTapeField
              key={w.edge}
              label={`From ${w.label}`}
              valueM={w.dist_m}
              unit={unit}
              onCommit={(raw) => onMoveFromWall(w, raw)}
            />
          ))}
        </div>
      </div>
    )
  }

  const isSeat = selection.type === 'seat'
  const heightM = isSeat
    ? room.seat.height_m
    : room.speakers[selection.label]?.height_m ?? room.speaker_height_m

  return (
    <div className="flex flex-wrap items-end justify-between gap-4">
      <div className="flex flex-wrap items-end gap-4">
        <div className="pb-1">
          <div className="text-xs font-semibold text-[#E6BC78]">
            {isSeat ? 'Mic Position 1 (Main Seat)' : `Speaker ${selection.label}`}
          </div>
          {speakerCheck && (
            <div className="text-[10px] font-mono-tech text-[#8C8F96] mt-0.5">
              Seat dist: {formatLen(speakerCheck.drawn_m, unit)}
              {speakerCheck.measured_m !== null && (
                <span className="text-[#4ADE80] ml-2">
                  (Mic: {formatLen(speakerCheck.measured_m, unit)})
                </span>
              )}
            </div>
          )}
        </div>
        {witnesses.map((w) => (
          <NumericTapeField
            key={w.edge}
            label={`From ${w.label}`}
            valueM={w.dist_m}
            unit={unit}
            onCommit={(raw) => onMoveFromWall(w, raw)}
          />
        ))}
        <NumericTapeField
          label={isSeat ? 'Ear Height' : 'Tweeter Height'}
          valueM={heightM}
          unit={unit}
          onCommit={(raw) => {
            const v = parseLenInput(raw, unit)
            if (!v || v < 0.05) return
            if (isSeat) {
              onUpdateRoom({ ...room, seat: { ...room.seat, height_m: v }, ear_height_m: v })
            } else {
              const sp = room.speakers[selection.label]
              if (!sp) return
              onUpdateRoom({
                ...room,
                speakers: { ...room.speakers, [selection.label]: { ...sp, height_m: v } },
              })
            }
          }}
        />
      </div>
    </div>
  )
}

function WallInspector({
  room,
  edge,
  unit,
  customShape,
  onUpdateWall,
  onSplit,
}: {
  room: RoomModel
  edge: number
  unit: RoomUnit
  customShape: boolean
  onUpdateWall: (fn: (prev: RoomWallMeta) => RoomWallMeta) => void
  onSplit: () => void
}) {
  const { len } = edgeGeom(room.polygon, edge)
  const meta = room.walls.find((w) => w.edge === edge) || { edge, material: 'hard' as const, openings: [] }

  const addOpening = (type: RoomOpening['type']) => {
    const w = Math.min(len * 0.5, type === 'door' ? 0.9 : 1.5)
    const off = Math.max(0.2, (len - w) * 0.5)
    onUpdateWall((prev) => ({
      ...prev,
      openings: [
        ...prev.openings,
        { id: `op_${Date.now().toString(36)}`, type, offset_m: Math.round(off * 100) / 100, width_m: Math.round(w * 100) / 100 },
      ],
    }))
  }

  return (
    <div className="space-y-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-3">
          <span className="text-xs font-semibold text-[#E6BC78]">
            {wallLabel(room.polygon, edge)} ({formatLen(len, unit)})
          </span>
          <select
            value={meta.material}
            onChange={(e) =>
              onUpdateWall((prev) => ({ ...prev, material: e.target.value as RoomWallMeta['material'] }))
            }
            className="bg-[#0B0C0E] border border-[#262932] rounded px-2 py-1 text-xs text-[#ECEAE4]"
          >
            <option value="hard">Concrete / Hard wall (rigid)</option>
            <option value="drywall">Lightweight / Drywall partition</option>
            <option value="window">Full glass / window</option>
            <option value="open">Open to adjacent room</option>
            <option value="absorptive">Already treated / heavy curtains</option>
          </select>
        </div>
        <div className="flex items-center gap-1.5">
          <button
            onClick={() => addOpening('window')}
            className="px-2 py-1 rounded border border-[#60A5FA]/40 text-[#93C5FD] text-[11px] hover:bg-[#60A5FA]/10 cursor-pointer"
          >
            + Window
          </button>
          <button
            onClick={() => addOpening('door')}
            className="px-2 py-1 rounded border border-[#E5A93C]/40 text-[#F2C97D] text-[11px] hover:bg-[#E5A93C]/10 cursor-pointer"
          >
            + Door
          </button>
          <button
            onClick={() => addOpening('open')}
            className="px-2 py-1 rounded border border-[#3A3E48] text-[#A0A4AE] text-[11px] hover:bg-[#1E2129] cursor-pointer"
          >
            + Open Arch
          </button>
          {customShape && (
            <button
              onClick={onSplit}
              className="px-2 py-1 rounded border border-[#D4A359]/40 text-[#E6BC78] text-[11px] hover:bg-[#D4A359]/10 cursor-pointer"
            >
              Split Wall
            </button>
          )}
        </div>
      </div>

      {meta.openings.length > 0 && (
        <div className="flex flex-wrap gap-2 pt-1">
          {meta.openings.map((op) => (
            <div
              key={op.id}
              className="flex items-center gap-2 bg-[#0D0F14] border border-[#242730] rounded px-2.5 py-1.5 text-[11px]"
            >
              <span className="uppercase text-[10px] font-semibold text-[#C8C6BE]">{op.type}</span>
              <span className="text-[#666A73]">offset</span>
              <input
                defaultValue={String(mToUnit(op.offset_m, unit))}
                onBlur={(e) => {
                  const v = parseLenInput(e.target.value, unit)
                  if (v === null) return
                  onUpdateWall((prev) => ({
                    ...prev,
                    openings: prev.openings.map((x) => (x.id === op.id ? { ...x, offset_m: Math.max(0, v) } : x)),
                  }))
                }}
                className="w-14 bg-[#14161C] border border-[#2A2E38] rounded px-1.5 py-0.5 font-mono-tech text-[#ECEAE4]"
              />
              <span className="text-[#666A73]">width</span>
              <input
                defaultValue={String(mToUnit(op.width_m, unit))}
                onBlur={(e) => {
                  const v = parseLenInput(e.target.value, unit)
                  if (!v || v < 0.2) return
                  onUpdateWall((prev) => ({
                    ...prev,
                    openings: prev.openings.map((x) => (x.id === op.id ? { ...x, width_m: v } : x)),
                  }))
                }}
                className="w-14 bg-[#14161C] border border-[#2A2E38] rounded px-1.5 py-0.5 font-mono-tech text-[#ECEAE4]"
              />
              <span className="text-[#666A73]">{unit}</span>
              <button
                onClick={() =>
                  onUpdateWall((prev) => ({
                    ...prev,
                    openings: prev.openings.filter((x) => x.id !== op.id),
                  }))
                }
                className="text-[#E06C65] hover:text-[#F28B82] cursor-pointer ml-1"
              >
                ×
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
