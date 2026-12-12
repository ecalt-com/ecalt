import { useCallback, useEffect, useRef, useState } from 'react'
import type { VisualMotion } from '../../lib/types'
import { useReducedMotion } from '../../lib/useReducedMotion'

// EVE T3 motion (backend visual_presentation_service.motion). Motion is never
// needed to understand a visual: with "reduce motion" on, every hook here
// returns the final, complete frame at once (`reduced: "static"`).

/** How many of `total` parts to show. `reveal` shows one more every step_ms. */
export function useReveal(total: number, motion?: VisualMotion | null) {
  const reduced = useReducedMotion()
  const animate = motion?.kind === 'reveal' && !reduced && total > 1
  const stepMs = Math.max(250, motion?.step_ms ?? 900)
  const [count, setCount] = useState(animate ? 1 : total)
  const [run, setRun] = useState(0)

  useEffect(() => {
    if (!animate) { setCount(total); return }
    setCount(1)
    const id = setInterval(() => {
      setCount((c) => {
        if (c + 1 >= total) clearInterval(id)
        return Math.min(c + 1, total)
      })
    }, stepMs)
    return () => clearInterval(id)
  }, [animate, total, stepMs, run])

  const replay = useCallback(() => setRun((r) => r + 1), [])
  return { count, animating: animate && count < total, canReplay: animate, replay }
}

/** 0 → 1 over duration_ms for `trace`; always 1 when reduced or not tracing. */
export function useTrace(motion?: VisualMotion | null) {
  const reduced = useReducedMotion()
  const animate = motion?.kind === 'trace' && !reduced
  const duration = Math.max(500, motion?.duration_ms ?? 3000)
  const [progress, setProgress] = useState(animate ? 0 : 1)
  const [run, setRun] = useState(0)
  const frame = useRef<number>()

  useEffect(() => {
    if (!animate) { setProgress(1); return }
    const start = performance.now()
    const tick = (now: number) => {
      const p = Math.min(1, (now - start) / duration)
      setProgress(p)
      if (p < 1) frame.current = requestAnimationFrame(tick)
    }
    setProgress(0)
    frame.current = requestAnimationFrame(tick)
    return () => { if (frame.current) cancelAnimationFrame(frame.current) }
  }, [animate, duration, run])

  const replay = useCallback(() => setRun((r) => r + 1), [])
  return { progress, canReplay: animate, replay }
}

/** CSS for a slow, single pan/zoom on a still (pan_zoom), or nothing. */
export function usePanZoom(motion?: VisualMotion | null) {
  const reduced = useReducedMotion()
  const animate = motion?.kind === 'pan_zoom' && !reduced
  const duration = Math.max(1000, motion?.duration_ms ?? 8000)
  const [on, setOn] = useState(false)
  useEffect(() => {
    if (!animate) return
    const id = requestAnimationFrame(() => setOn(true))
    return () => cancelAnimationFrame(id)
  }, [animate])
  if (!animate) return undefined
  return {
    transform: on ? 'scale(1.08) translate(-1.5%, -1%)' : 'scale(1)',
    transition: `transform ${duration}ms ease-out`,
    transformOrigin: 'center',
  } as const
}

/** "Nice" axis ticks (1, 2, 5 × 10^n) covering [lo, hi]. */
export function niceTicks(lo: number, hi: number, target = 6): number[] {
  if (!(hi > lo)) return [lo]
  const raw = (hi - lo) / target
  const mag = Math.pow(10, Math.floor(Math.log10(raw)))
  const step = [1, 2, 5, 10].map((m) => m * mag).find((s) => s >= raw) ?? 10 * mag
  const out: number[] = []
  for (let v = Math.ceil(lo / step) * step; v <= hi + step * 1e-9; v += step) out.push(Number(v.toPrecision(12)))
  return out
}
