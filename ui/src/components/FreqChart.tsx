import { useEffect, useRef } from 'react'

export interface PlotSeries {
  label: string
  f: number[]
  db: number[]
  color: string
  width?: number
  dashed?: boolean
}

interface Props {
  series: PlotSeries[]
  height?: number
  ymin?: number
  ymax?: number
  emptyText?: string
}

const F_TICKS = [20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000]

export function FreqChart({
  series,
  height = 240,
  ymin = -24,
  ymax = 16,
  emptyText = 'No frequency data yet',
}: Props) {
  const ref = useRef<HTMLCanvasElement>(null)

  useEffect(() => {
    const canvas = ref.current
    if (!canvas) return
    const ctx = canvas.getContext('2d')
    if (!ctx) return

    const dpr = window.devicePixelRatio || 1
    const w = canvas.clientWidth || 640
    const h = height
    canvas.width = Math.round(w * dpr)
    canvas.height = Math.round(h * dpr)
    ctx.scale(dpr, dpr)

    const pad = { l: 42, r: 16, t: 14, b: 26 }
    const pw = w - pad.l - pad.r
    const ph = h - pad.t - pad.b

    // Studio obsidian analyzer background
    ctx.fillStyle = '#090A0C'
    ctx.fillRect(0, 0, w, h)

    const xOf = (f: number) => {
      const clamped = Math.max(20, Math.min(20000, f))
      return pad.l + (Math.log10(clamped / 20) / Math.log10(20000 / 20)) * pw
    }
    const yOf = (db: number) => {
      const clamped = Math.max(ymin, Math.min(ymax, db))
      return pad.t + ((ymax - clamped) / (ymax - ymin)) * ph
    }

    // Hairline analyzer graticule
    ctx.lineWidth = 1
    for (const f of F_TICKS) {
      const x = Math.round(xOf(f)) + 0.5
      ctx.strokeStyle = f === 100 || f === 1000 || f === 10000 ? '#1E2127' : '#15171B'
      ctx.beginPath()
      ctx.moveTo(x, pad.t)
      ctx.lineTo(x, pad.t + ph)
      ctx.stroke()
    }
    const step = ymax - ymin > 36 ? 10 : 6
    for (let db = Math.ceil(ymin / step) * step; db <= ymax; db += step) {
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

    // X-axis frequency ticks
    ctx.fillStyle = '#6A6E77'
    ctx.textAlign = 'center'
    ctx.textBaseline = 'top'
    for (const f of F_TICKS) {
      const lbl = f >= 1000 ? `${f / 1000}k` : `${f}`
      ctx.fillText(lbl, xOf(f), pad.t + ph + 7)
    }

    // Plot area border
    ctx.strokeStyle = '#1E2127'
    ctx.strokeRect(pad.l + 0.5, pad.t + 0.5, pw - 1, ph - 1)

    const valid = series.filter((s) => s.f.length > 1 && s.db.length > 1)
    if (valid.length === 0) {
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

    for (const s of valid) {
      ctx.strokeStyle = s.color
      ctx.lineWidth = s.width ?? 1.8
      ctx.setLineDash(s.dashed ? [4, 4] : [])
      ctx.beginPath()
      for (let i = 0; i < s.f.length; i++) {
        const x = xOf(s.f[i])
        const y = yOf(s.db[i])
        if (i === 0) ctx.moveTo(x, y)
        else ctx.lineTo(x, y)
      }
      ctx.stroke()
    }
    ctx.restore()
  }, [series, height, ymin, ymax, emptyText])

  return (
    <div className="relative rounded-lg studio-recessed overflow-hidden">
      <canvas ref={ref} style={{ width: '100%', height }} className="block" />
      {series.length > 0 && (
        <div className="absolute top-2.5 right-3 flex flex-wrap gap-3 bg-[#0C0D0F]/90 backdrop-blur px-2.5 py-1 rounded border border-[#22252A]">
          {series.map((s) => (
            <div key={s.label} className="flex items-center gap-1.5 text-[10px] font-mono-tech text-[#C9C7C0]">
              <span
                className="inline-block w-2.5 h-0.5 rounded-full"
                style={{ backgroundColor: s.color }}
              />
              <span>{s.label}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
