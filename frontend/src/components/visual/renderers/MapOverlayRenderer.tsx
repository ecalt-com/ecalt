import { useEffect, useState } from 'react'
import { geoEquirectangular, geoPath } from 'd3-geo'
import { feature } from 'topojson-client'
import type { FeatureCollection, Geometry } from 'geojson'
import type { MapOverlayRecipe } from '../../../lib/types'
import { VisualCard, VisualTitle } from '../shared'
import { ISO_NUMERIC } from '../isoNumeric'

const W = 560, H = 320

type Countries = FeatureCollection<Geometry, { name: string }>
let cache: Promise<Countries> | null = null

// Natural Earth 110m from the bundled world-atlas package, loaded on demand
// (its own chunk). No map tiles, no third-party requests (CSP stays as is).
function loadCountries(): Promise<Countries> {
  cache ??= import('world-atlas/countries-110m.json').then((m) => {
    const topo = (m as unknown as { default: Parameters<typeof feature>[0] }).default
    return feature(topo, (topo as unknown as { objects: { countries: Parameters<typeof feature>[1] } }).objects.countries) as unknown as Countries
  })
  return cache
}

// Equirectangular, framed on bounds [west, south, east, north]. west > east
// means the box crosses the date line: rotate so the box is centred.
export default function MapOverlayRenderer({ recipe }: { recipe: MapOverlayRecipe }) {
  const [countries, setCountries] = useState<Countries | null>(null)
  const [failed, setFailed] = useState(false)
  useEffect(() => { loadCountries().then(setCountries).catch(() => setFailed(true)) }, [])

  const [west, south, east, north] = recipe.bounds
  const span = ((east - west) % 360 + 360) % 360 || 360
  const centerLon = west + span / 2
  const centerLat = (south + north) / 2
  const rad = Math.PI / 180
  const k = Math.min(W / (span * rad), H / ((north - south) * rad)) * 0.96
  const projection = geoEquirectangular()
    .rotate([-centerLon, 0])
    .scale(k)
    .translate([W / 2, H / 2 + k * centerLat * rad])
    .clipExtent([[0, 0], [W, H]])
  const path = geoPath(projection)
  const highlighted = new Set((recipe.highlightCountries ?? []).map((c) => ISO_NUMERIC[c]).filter(Boolean))

  return (
    <VisualCard>
      <VisualTitle keepCase>{recipe.title}</VisualTitle>
      <div className="relative w-full max-w-[600px]">
        <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-auto rounded-xl bg-sky-50 dark:bg-slate-900/60" aria-hidden="true">
          {countries?.features.map((f, i) => (
            <path
              key={String(f.id ?? i)} d={path(f) ?? undefined}
              className={highlighted.has(String(f.id))
                ? 'fill-violet-400 stroke-violet-700 dark:fill-violet-500/70 dark:stroke-violet-300'
                : 'fill-slate-200 stroke-white dark:fill-slate-700/70 dark:stroke-slate-900'}
              strokeWidth={0.6}
            />
          ))}
          {(recipe.markers ?? []).map((m) => {
            const p = projection([m.lon, m.lat])
            if (!p) return null
            return (
              <g key={m.id} transform={`translate(${p[0]},${p[1]})`}>
                <path d="M0,0 C-6,-9 -8,-12 -8,-16 A8,8 0 1 1 8,-16 C8,-12 6,-9 0,0 z" className="fill-rose-500 stroke-white" strokeWidth={1.2} />
                <circle cy={-16} r={3} className="fill-white" />
                <text x={11} y={-12} fontSize={12} fontWeight={600} className="fill-slate-800 dark:fill-slate-100 stroke-white/80 dark:stroke-slate-900/80" paintOrder="stroke" strokeWidth={3}>{m.label}</text>
              </g>
            )
          })}
        </svg>
        {!countries && !failed && <div className="absolute inset-0 flex items-center justify-center text-xs text-slate-400">Loading map…</div>}
      </div>
      {(recipe.highlightCountries?.length ?? 0) > 0 && (
        <p className="text-[11px] text-slate-400 mt-1.5">Highlighted: {recipe.highlightCountries!.join(', ')}</p>
      )}
    </VisualCard>
  )
}
