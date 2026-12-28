import { useEffect, useRef } from 'react'

interface Props {
  /** Latest raw spectrum snapshot updated out-of-band in a ref (avoids React re-renders). */
  dataRef: React.MutableRefObject<{ f: number[]; db: number[] } | null>
  height?: number
  ymin?: number
  ymax?: number
  emptyText?: string
}

const F_TICKS = [20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000]

/**
 * 60 fps hardware-style Real-Time Analyzer canvas.
 * Reads directly from `dataRef` inside requestAnimationFrame so audio telemetry
 * never triggers React component tree re-renders, and applies fast-attack /
 * smooth-release ballistics plus a peak-hold envelope.
 */
export function LiveSpectrum({
  dataRef,
  height = 200,
  ymin = -42,
  ymax = 18,
  emptyText = 'Awaiting live audio signal...',
}: Props) {
  const canvasRef = useRef<HTMLCanvasElement>(null)

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const ctx = canvas.getContext('2d')
    if (!ctx) return

    let raf = 0
    let smooth: Float32Array | null = null
    let peak: Float32Array | null = null
    let freqs: number[] | null = null
    let curYmin = ymin
    let curYmax = ymax
    let lastW = 0
    let lastH = 0
    let lastTs = performance.now()

    const draw = (now: number) => {
      raf = window.requestAnimationFrame(draw)
      const dt = Math.min(0.1, Math.max(0.004, (now - lastTs) / 1000))
      lastTs = now

      const dpr = window.devicePixelRatio || 1
      const w = canvas.clientWidth || 640
      const h = height
      const bw = Math.round(w * dpr)
      const bh = Math.round(h * dpr)
      if (bw !== lastW || bh !== lastH) {
        canvas.width = bw
        canvas.height = bh
        lastW = bw
        lastH = bh
      }
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0)

      const pad = { l: 42, r: 16, t: 14, b: 26 }
      const pw = w - pad.l - pad.r
      const ph = h - pad.t - pad.b

      // Update smoothed spectrum & peak BEFORE computing auto-range Y bounds
      const snap = dataRef.current
      if (snap && snap.f.length > 1 && snap.db.length === snap.f.length) {
        const n = snap.db.length
        if (!smooth || smooth.length !== n) {
          smooth = new Float32Array(snap.db)
          peak = new Float32Array(snap.db)
          freqs = snap.f
          // Snap initial Y-range immediately to the incoming signal level
          let hi = -120
          for (let i = 0; i < n; i++) if (snap.db[i] > hi) hi = snap.db[i]
          curYmax = Math.ceil((hi + 8) / 6) * 6
          curYmin = curYmax - 60
        } else {
          freqs = snap.f
          // Frame-rate-independent fast attack / smooth release ballistics
          const atk = 1 - Math.exp(-dt / 0.025)
          const rel = 1 - Math.exp(-dt / 0.14)
          const pkDrop = 10.0 * dt
          let hi = -120
          let lo = 120
          for (let i = 0; i < n; i++) {
            const target = snap.db[i]
            const cur = smooth[i]
            const next = cur + (target - cur) * (target > cur ? atk : rel)
            smooth[i] = next
            if (peak) {
              peak[i] = next >= peak[i] ? next : Math.max(next, peak[i] - pkDrop)
              if (peak[i] > hi) hi = peak[i]
            } else if (next > hi) {
              hi = next
            }
            if (next < lo) lo = next
          }
          // Smooth auto-ranging Y-axis: expand quickly so peaks never clip, relax gently
          const wantMax = Math.max(-24, Math.ceil((hi + 8) / 6) * 6)
          const wantSpan = Math.max(54, Math.min(84, Math.ceil((wantMax - lo + 8) / 12) * 12))
          const wantMin = wantMax - wantSpan
          const rUp = 1 - Math.exp(-dt / 0.12)
          const rDn = 1 - Math.exp(-dt / 1.4)
          curYmax += (wantMax - curYmax) * (wantMax > curYmax ? rUp : rDn)
          curYmin += (wantMin - curYmin) * (wantMin < curYmin ? rUp : rDn)
        }
      } else if (smooth && peak) {
        const drop = 28.0 * dt
        let anyAbove = false
        for (let i = 0; i < smooth.length; i++) {
          smooth[i] = Math.max(curYmin - 6, smooth[i] - drop)
          peak[i] = Math.max(curYmin - 6, peak[i] - drop * 0.6)
          if (peak[i] > curYmin) anyAbove = true
        }
        if (!anyAbove) {
          smooth = null
          peak = null
        }
      }

      ctx.fillStyle = '#090A0C'
      ctx.fillRect(0, 0, w, h)

      const xOf = (f: number) => {
        const clamped = Math.max(20, Math.min(20000, f))
        return pad.l + (Math.log10(clamped / 20) / Math.log10(20000 / 20)) * pw
      }
      const yOf = (db: number) => {
        const clamped = Math.max(curYmin, Math.min(curYmax, db))
        return pad.t + ((curYmax - clamped) / Math.max(1, curYmax - curYmin)) * ph
      }

      // Graticule
      ctx.lineWidth = 1
      for (const f of F_TICKS) {
        const x = Math.round(xOf(f)) + 0.5
        ctx.strokeStyle = f === 100 || f === 1000 || f === 10000 ? '#1E2127' : '#15171B'
        ctx.beginPath()
        ctx.moveTo(x, pad.t)
        ctx.lineTo(x, pad.t + ph)
        ctx.stroke()
      }
      const step = curYmax - curYmin > 60 ? 15 : 10
      for (let db = Math.ceil(curYmin / step) * step; db <= curYmax; db += step) {
        const y = Math.round(yOf(db)) + 0.5
        ctx.strokeStyle = db === 0 ? '#32363E' : '#17191E'
        ctx.beginPath()
        ctx.moveTo(pad.l, y)
        ctx.lineTo(pad.l + pw, y)
        ctx.stroke()

        ctx.fillStyle = '#6A6E77'
        ctx.font = '10px "SF Mono", ui-monospace, Menlo, monospace'
        ctx.textAlign = 'right'
        ctx.textBaseline = 'middle'
        ctx.fillText(`${db > 0 ? '+' : ''}${db}`, pad.l - 7, y)
      }

      ctx.fillStyle = '#6A6E77'
      ctx.textAlign = 'center'
      ctx.textBaseline = 'top'
      for (const f of F_TICKS) {
        const lbl = f >= 1000 ? `${f / 1000}k` : `${f}`
        ctx.fillText(lbl, xOf(f), pad.t + ph + 7)
      }

      ctx.strokeStyle = '#1E2127'
      ctx.strokeRect(pad.l + 0.5, pad.t + 0.5, pw - 1, ph - 1)

      if (!smooth || !freqs) {
        ctx.fillStyle = '#585C64'
        ctx.font = '12px -apple-system, BlinkMacSystemFont, sans-serif'
        ctx.textAlign = 'center'
        ctx.textBaseline = 'middle'
        ctx.fillText(emptyText, pad.l + pw / 2, pad.t + ph / 2)
        return
      }

      ctx.save()
      ctx.beginPath()
      ctx.rect(pad.l, pad.t, pw, ph)
      ctx.clip()

      // Soft brass gradient fill under live curve
      const grad = ctx.createLinearGradient(0, pad.t, 0, pad.t + ph)
      grad.addColorStop(0, 'rgba(212, 163, 89, 0.28)')
      grad.addColorStop(1, 'rgba(212, 163, 89, 0.01)')

      ctx.beginPath()
      for (let i = 0; i < freqs.length; i++) {
        const x = xOf(freqs[i])
        const y = yOf(smooth[i])
        if (i === 0) ctx.moveTo(x, y)
        else ctx.lineTo(x, y)
      }
      ctx.lineTo(xOf(freqs[freqs.length - 1]), pad.t + ph)
      ctx.lineTo(xOf(freqs[0]), pad.t + ph)
      ctx.closePath()
      ctx.fillStyle = grad
      ctx.fill()

      // Peak-hold envelope
      if (peak) {
        ctx.strokeStyle = 'rgba(230, 188, 120, 0.35)'
        ctx.lineWidth = 1
        ctx.beginPath()
        for (let i = 0; i < freqs.length; i++) {
          const x = xOf(freqs[i])
          const y = yOf(peak[i])
          if (i === 0) ctx.moveTo(x, y)
          else ctx.lineTo(x, y)
        }
        ctx.stroke()
      }

      // Live trace
      ctx.strokeStyle = '#E6BC78'
      ctx.lineWidth = 1.8
      ctx.beginPath()
      for (let i = 0; i < freqs.length; i++) {
        const x = xOf(freqs[i])
        const y = yOf(smooth[i])
        if (i === 0) ctx.moveTo(x, y)
        else ctx.lineTo(x, y)
      }
      ctx.stroke()

      ctx.restore()
    }

    raf = window.requestAnimationFrame(draw)
    return () => window.cancelAnimationFrame(raf)
  }, [dataRef, height, ymin, ymax, emptyText])

  return (
    <div className="relative rounded-lg studio-recessed overflow-hidden">
      <canvas ref={canvasRef} style={{ width: '100%', height }} className="block" />
      <div className="absolute top-2.5 right-3 flex items-center gap-3 bg-[#0C0D0F]/90 backdrop-blur px-2.5 py-1 rounded border border-[#22252A]">
        <div className="flex items-center gap-1.5 text-[10px] font-mono-tech text-[#C9C7C0]">
          <span className="inline-block w-2.5 h-0.5 rounded-full bg-[#E6BC78]" />
          <span>Live RTA</span>
        </div>
        <div className="flex items-center gap-1.5 text-[10px] font-mono-tech text-[#8C8F96]">
          <span className="inline-block w-2.5 h-0.5 rounded-full bg-[#E6BC78]/40" />
          <span>Peak</span>
        </div>
      </div>
    </div>
  )
}
