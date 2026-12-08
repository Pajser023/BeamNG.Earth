// The map's line of a long GPS route at the view's level of detail (EarthMap.vue). The route the GPS holds is simplified
// past its first stretch (server routing.detailed: at most 6,000 points, so the far part cut across bends); the map asks
// the server for the full-detail line inside its view, simplified to the zoom (server routing.Continuation.view,
// route_detail), and draws that instead, as web maps do: a line as sharp as the zoom shows, at any distance.
import { TILE } from "./mapmath.js"

export const DETAIL_MARGIN = 0.5      // the view asked for with half its size more on each side (panning stays covered)
export const DETAIL_MPP_STEP = 1.5    // asked again when the zoom changed more than this (finer, or much coarser)
export const CAR_ON_LINE_M = 300      // the car this near the line: the done / ahead split at its place on it

// metres per screen pixel at the view's centre (web mercator)
export function metresPerPixel(lat, z) {
  return (40075016.686 * Math.cos((lat * Math.PI) / 180)) / (TILE * Math.pow(2, z))
}

// the box to ask for: the view ([west, south, east, north], mapmath.viewBox) with DETAIL_MARGIN of it around; null for
// a view across the antimeridian or the whole world (the GPS's own line is drawn there)
export function requestBox(box) {
  const [w, s, e, n] = box
  if (!(w < e) || e - w >= 180) return null
  const mx = (e - w) * DETAIL_MARGIN, my = (n - s) * DETAIL_MARGIN
  return { s: Math.max(-85, s - my), w: Math.max(-180, w - mx), n: Math.min(85, n + my), e: Math.min(180, e + mx) }
}

// does the detail fetched (detail: { route, box: {s, w, n, e}, mpp }) still serve this route's view?
export function covers(detail, routeId, box, mpp) {
  if (!detail || detail.route !== routeId || !box) return false
  const [w, s, e, n] = box
  const b = detail.box
  if (!(w >= b.w && e <= b.e && s >= b.s && n <= b.n)) return false
  return mpp >= detail.mpp / DETAIL_MPP_STEP && mpp <= detail.mpp * DETAIL_MPP_STEP
}

// the car's distance along the route (m, the pieces' s): its place on the line when it is near it, else the share of
// the route driven (remaining of dist, the GPS's own) of the line's length
export function carAlong(pieces, lat, lon, length, remaining, dist) {
  let best = null
  if (lat != null && lon != null && isFinite(lat) && isFinite(lon)) {
    const c = Math.cos((lat * Math.PI) / 180), m = 111320
    for (const p of pieces) {
      for (let i = 1; i < p.length; i++) {
        const ax = (p[i - 1][1] - lon) * m * c, ay = (p[i - 1][0] - lat) * m
        const bx = (p[i][1] - lon) * m * c, by = (p[i][0] - lat) * m
        const dx = bx - ax, dy = by - ay, l2 = dx * dx + dy * dy
        const t = l2 > 0 ? Math.max(0, Math.min(1, -(ax * dx + ay * dy) / l2)) : 0
        const d = Math.hypot(ax + t * dx, ay + t * dy)
        if (best === null || d < best.d) best = { d, s: p[i - 1][2] + t * (p[i][2] - p[i - 1][2]) }
      }
    }
  }
  if (best && best.d <= CAR_ON_LINE_M) return best.s
  if (length > 0 && dist > 0 && remaining != null && isFinite(remaining)) return length * Math.max(0, Math.min(1, 1 - remaining / dist))
  return 0
}

// SVG path data of the pieces ([[lat, lon, s]...]) split at the car's distance along: { done, ahead } (toXY: lat, lon
// -> {x, y} on screen); "" for a part with nothing to draw
export function paths(pieces, carS, toXY) {
  const done = [], ahead = []
  const pt = (lat, lon) => { const q = toXY(lat, lon); return `${q.x.toFixed(1)},${q.y.toFixed(1)}` }
  for (const p of pieces) {
    if (p.length < 2) continue
    let d = [], a = []
    for (let i = 0; i < p.length; i++) {
      const [lat, lon, s] = p[i]
      if (i > 0) {
        const [plat, plon, ps] = p[i - 1]
        if ((ps < carS && s > carS) || (ps > carS && s < carS)) {      // (the car between these two: split there)
          const t = (carS - ps) / (s - ps)
          const cut = pt(plat + t * (lat - plat), plon + t * (lon - plon))
          d.push(cut)
          a.push(cut)
        }
      }
      ;(s <= carS ? d : a).push(pt(lat, lon))
    }
    if (d.length >= 2) done.push("M" + d.join("L"))
    if (a.length >= 2) ahead.push("M" + a.join("L"))
  }
  return { done: done.join(" "), ahead: ahead.join(" ") }
}
