export interface BrowserMicDevice {
  deviceId: string
  label: string
  isUmik: boolean
}

export function browserMicSupported(): boolean {
  return Boolean(
    typeof window !== 'undefined' &&
      window.isSecureContext &&
      navigator.mediaDevices &&
      typeof navigator.mediaDevices.getUserMedia === 'function'
  )
}

export async function listBrowserMics(): Promise<BrowserMicDevice[]> {
  if (!browserMicSupported()) return []
  // Request brief permission so device labels are populated by the browser
  const probe = await navigator.mediaDevices.getUserMedia({ audio: true })
  probe.getTracks().forEach((t) => t.stop())

  const devs = await navigator.mediaDevices.enumerateDevices()
  const mics = devs
    .filter((d) => d.kind === 'audioinput')
    .map((d, idx) => {
      const label = d.label || `Browser Microphone ${idx + 1}`
      return {
        deviceId: d.deviceId,
        label,
        isUmik: label.toLowerCase().includes('umik'),
      }
    })
  mics.sort((a, b) => Number(b.isUmik) - Number(a.isUmik) || a.label.localeCompare(b.label))
  return mics
}

export async function recordBrowserMic(
  deviceId: string,
  seconds: number,
  onReady: () => Promise<void>,
  onProgress?: (frac: number) => void
): Promise<{ pcm: Float32Array; sampleRate: number }> {
  const constraints: MediaStreamConstraints = {
    audio: {
      ...(deviceId ? { deviceId: { exact: deviceId } } : {}),
      echoCancellation: false,
      noiseSuppression: false,
      autoGainControl: false,
      channelCount: 1,
    },
  }
  const stream = await navigator.mediaDevices.getUserMedia(constraints)
  const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext
  const ctx = new AudioCtx({ sampleRate: 48000 })
  const src = ctx.createMediaStreamSource(stream)
  // ScriptProcessorNode works reliably across Safari, Chrome, Firefox, and iPadOS without worklet URL bundling
  const proc = ctx.createScriptProcessor(4096, 1, 1)
  const sink = ctx.createGain()
  sink.gain.value = 0

  const chunks: Float32Array[] = []
  let recorded = 0
  const targetSamples = Math.ceil(seconds * ctx.sampleRate)

  let finishResolve: (() => void) | null = null
  const donePromise = new Promise<void>((resolve) => {
    finishResolve = resolve
  })

  proc.onaudioprocess = (ev) => {
    const inp = ev.inputBuffer.getChannelData(0)
    const copy = new Float32Array(inp.length)
    copy.set(inp)
    chunks.push(copy)
    recorded += copy.length
    if (onProgress) onProgress(Math.min(0.95, recorded / Math.max(1, targetSamples)))
    if (recorded >= targetSamples && finishResolve) {
      const r = finishResolve
      finishResolve = null
      r()
    }
  }

  src.connect(proc)
  proc.connect(sink)
  sink.connect(ctx.destination)

  try {
    await ctx.resume()
    await onReady()
    await donePromise
  } finally {
    proc.disconnect()
    src.disconnect()
    sink.disconnect()
    stream.getTracks().forEach((t) => t.stop())
    await ctx.close().catch(() => {})
  }

  const out = new Float32Array(recorded)
  let offset = 0
  for (const c of chunks) {
    out.set(c, offset)
    offset += c.length
  }
  return { pcm: out, sampleRate: ctx.sampleRate }
}

export function float32ToBase64(arr: Float32Array): string {
  const bytes = new Uint8Array(arr.buffer, arr.byteOffset, arr.byteLength)
  const CHUNK = 0x8000
  const parts: string[] = []
  for (let i = 0; i < bytes.length; i += CHUNK) {
    parts.push(String.fromCharCode(...bytes.subarray(i, i + CHUNK)))
  }
  return btoa(parts.join(''))
}
