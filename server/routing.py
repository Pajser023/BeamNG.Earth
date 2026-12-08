"""Whole-route planning for the world map's GPS (the user, 2026-10-14: "have the server plan out the whole route so
it can work with much longer distances").

The game's own road graph (navgraph.py) only covers ~1 km around the player, so the route itself comes from OSRM
on OpenStreetMap data, the FOSSGIS-hosted instance (https://routing.openstreetmap.de; fair use: a valid
User-Agent, at most ~1 request a second, no bulk use; netfetch's routing.openstreetmap.de policy). One request per
destination (and per re-route when the player leaves the route); the geometry is simplified and sent to the mod,
which draws it on the map and steers the stock route arrows along it on its local graph (gps.lua).
"""
import json
import math
import urllib.parse
import dmath
import dnp
import numpy as np

import netfetch

# "Avoid highways" (GitHub #330): FOSSGIS's OSRM has no exclude=motorway, its Valhalla has use_highways=0 (a trip over
# 1500 km crow-fly is refused there: the normal route is used, like for any other failure)
VALHALLA_URL = "https://valhalla1.openstreetmap.de/route?json="
OSRM_URL = "https://routing.openstreetmap.de/routed-car/route/v1/driving/{coords}" \
           "?overview=full&geometries=geojson&steps=true"
# Waypoints between the start and the destination (GitHub #935 / #886: a charging stop, a route with several stops):
# OSRM's own intermediate coordinates, at most MAX_VIA of them (one request for the whole trip, the FOSSGIS fair use).
MAX_VIA = 10
# The most an OSRM answer may be, on the wire and decoded (netfetch.Fetcher.get max_bytes), checked before any JSON
# decode: a larger one is refused (netfetch.TooLarge) and the route fails like any other fetch failure, not asked
# again. Before, a gzip answer could decode to 256 MiB (netfetch.GZIP_MAX_BYTES) and a plain one had no limit (Codex
# r323 P1-1). Sizes (estimates, not measured with this URL): NY->LA, 4,497 km with 34,642 vertices and 1,747
# intersections (docs/research/2026-10-10-long-distance-gps.md), is ~1.9 MB as geojson (the vertices twice: overview
# and steps) = ~0.4 KB/km; an 8.6 km Paris route is 36 KB = 4.1 KB/km. 16 MiB (the user's choice)
# is ~40,000 km of route at the NY->LA density but only ~4,100 km at the Paris (dense city) density; NY->LA itself
# is ~1.9 MB, far under it.
OSRM_MAX_BYTES = 16 * 1024 * 1024
SIMPLIFY_M = 4.0
MAX_POINTS = 6000
# A route too long for MAX_POINTS at SIMPLIFY_M: only the far part is made coarser. One tolerance for the whole route
# (as before) left a 10,000 km route's line up to a few hundred metres off the road right in front of the car: the
# GPS (gps.lua ON_GRAPH_M 25 m) found none of it on the road and drew its arrows across the fields, autodrive held,
# and the server's prediction along the route (ROUTE_NEAR_M 40 m, reach.py ROUTE_M 20 m) took the car as off it.
# The first DETAIL_M stay at SIMPLIFY_M; the mod plans again before it drives past them ("detail" in the answer).
DETAIL_M = 150_000.0
DETAIL_MIN_M = 5_000.0          # (a full-detail part this short at least, however dense the route)
DETAIL_SHARE = 0.75             # (the full-detail part takes at most this share of the points)
# The server's own copy of the route (prediction along it, Download along the GPS route, Pre-cache route) is never
# sent to the mod: full detail as far as "Download along the GPS route: route" reaches (earthd ROUTE_WHOLE_MAX_M), the
# rest coarser within SERVER_MAX_POINTS
SERVER_DETAIL_M = 500_000.0
SERVER_MAX_POINTS = 20_000
ATTRIBUTION = "Routing: OSRM (FOSSGIS), data (c) OpenStreetMap contributors (ODbL)"


BEARING_RANGE = 60          # degrees either side of the car's heading the start may take


def url(lat0, lon0, lat1, lon1, bearing=None, via=()):
    """bearing: the car's heading (compass degrees): the route starts on a road the car can follow that way. via:
    [(lat, lon)] the route passes through on the way, in order (at most MAX_VIA)."""
    pts = [(lat0, lon0)] + list(via)[:MAX_VIA] + [(lat1, lon1)]
    u = OSRM_URL.format(coords=";".join(f"{float(lo):.6f},{float(la):.6f}" for la, lo in pts))
    if bearing is not None:         # (the start's bearing, none for the others: as many entries as coordinates)
        u += f"&bearings={int(bearing) % 360},{BEARING_RANGE}" + ";" * (len(pts) - 1)
    return u


def _xy(lat, lon, lat_ref):
    m = 111320.0
    return lon * m * dmath.cos(math.radians(lat_ref)), lat * m


def _unwrap(points):
    """A continuous longitude along the route: crossing +/-180 takes the short way, not through Greenwich."""
    out = []
    offset = 0.0
    previous = points[0][1]
    for lat, lon in points:
        delta = lon + offset - previous
        if delta > 180.0:
            offset -= 360.0
        elif delta < -180.0:
            offset += 360.0
        previous = lon + offset
        out.append((lat, previous))
    return out


def simplify(points, tol_m=SIMPLIFY_M):
    """points [(lat, lon)] with the vertices closer than tol_m to their neighbours' line dropped (Ramer-Douglas-
    Peucker, iterative). Pure."""
    n = len(points)
    if n < 3:
        return list(points)
    lat_ref = points[0][0]
    xy = [_xy(la, lo, lat_ref) for la, lo in _unwrap(points)]
    keep = [False] * n
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        ax, ay = xy[a]
        bx, by = xy[b]
        dx, dy = bx - ax, by - ay
        L2 = dx * dx + dy * dy
        best, bi = -1.0, -1
        for i in range(a + 1, b):
            px, py = xy[i]
            if L2 > 0:
                t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
                qx, qy = ax + t * dx, ay + t * dy
            else:
                qx, qy = ax, ay
            d = dnp.sq(px - qx) + dnp.sq(py - qy)
            if d > best:
                best, bi = d, i
        if bi > 0 and best > tol_m * tol_m:
            keep[bi] = True
            stack += [(a, bi), (bi, b)]
    return [p for p, k in zip(points, keep) if k]


def _cut(points, limit_m):
    """(i, s): the first vertex of points [(lat, lon)] at least limit_m along the route and its distance along it, or
    the last vertex and the route's length when it is shorter. Each segment measured at its own latitude (a long
    route's lengths at the start's latitude only would drift). Pure."""
    m = 111320.0
    continuous = _unwrap(points)
    s = 0.0
    for i in range(1, len(points)):
        (la0, lo0), (la1, lo1) = continuous[i - 1], continuous[i]
        s += math.hypot((lo1 - lo0) * m * dmath.cos(math.radians((la0 + la1) / 2)), (la1 - la0) * m)
        if s >= limit_m:
            return i, s
    return len(points) - 1, s


def detailed(points, detail_m=DETAIL_M, max_points=MAX_POINTS):
    """(points, detail): points [(lat, lon)] (already simplified at SIMPLIFY_M) within max_points, the first detail_m
    of them as they are and only the rest coarser (its tolerance doubled until the whole fits), and detail: the metres
    kept at full detail, or None when the route fits as it is (the very same list then). A route so dense that its
    first detail_m would take over DETAIL_SHARE of the points keeps a shorter stretch (halved, DETAIL_MIN_M at least).
    Pure."""
    if len(points) <= max_points:
        return points, None
    while True:
        cut, head_m = _cut(points, detail_m)
        if cut + 1 <= max_points * DETAIL_SHARE or detail_m <= DETAIL_MIN_M:
            break
        detail_m = max(DETAIL_MIN_M, detail_m / 2)
    head, tail = points[:cut + 1], points[cut:]        # (the cut vertex in both: the line stays joined)
    tol = SIMPLIFY_M
    while len(head) + len(tail) - 1 > max_points and len(tail) > 2:
        tol *= 2
        tail = simplify(tail, tol)                      # (the coarser tail from the coarse one: cheap, as before)
    return head + tail[1:], head_m


# A long route continued along its own line (Continuation): when the mod plans again toward the same destination (its
# refresh before the full-detail stretch ends, gps.lua M.refine) and the car is on the route, the rest of the route is
# cut from the full-detail copy kept here instead of asking the router again: no request to fail or be rate limited
# while the car drives toward the simplified part (2026-12-05: "autodrive drives off at jagged parts"), the same road.
CONT_NEAR_M = 60.0              # the car this near the route's line: on it
CONT_AHEAD_M = 400_000.0        # its place looked for this far past the last one found (a route passing a place twice)
CONT_BACK = 50                  # (and this many points behind it)
# The map's view of a long route (detail_view): its full-detail line inside the view, simplified to the view's metres
# per pixel (a line as sharp as the zoom shows, as web maps draw routes) and at most VIEW_MAX_POINTS
VIEW_MAX_POINTS = 30_000
VIEW_TOL_PER_PX = 0.5           # (the simplification: half a screen pixel)


class Continuation:
    """A long route kept whole (its full-detail points [[lat, lon]...], the router's dist and dur, steps, legs) with
    what it was planned toward (dest, via, avoid): rest() cuts the rest of it from where the car is, view() its line
    inside a box. Numpy (dnp) over the points: ~100k for 10,000 km."""

    def __init__(self, rid, full, dist, dur, steps, legs, dest, via, avoid):
        self.id = rid
        self.lat = np.array([float(p[0]) for p in full])
        self.lon = np.array([float(p[1]) for p in full])
        m = 111320.0
        lon = np.degrees(np.unwrap(np.radians(self.lon)))
        dx = np.diff(lon) * m * dnp.cos(np.radians((self.lat[1:] + self.lat[:-1]) / 2))
        dy = np.diff(self.lat) * m
        self.s = np.concatenate([[0.0], np.cumsum(dnp.hypot(dx, dy))])
        self.dist, self.dur = float(dist or 0.0), float(dur or 0.0)
        self.scale = self.dist / self.s[-1] if self.s[-1] > 0 and self.dist > 0 else 1.0    # router m per line m
        self.steps, self.legs = steps, legs
        self.dest = (round(float(dest[0]), 5), round(float(dest[1]), 5))
        self.via = [(round(float(a), 5), round(float(b), 5)) for a, b in via]
        self.avoid = bool(avoid)
        self.pos = 0

    def matches(self, lat1, lon1, via, avoid):
        """Planned toward the same destination, through the same stops still ahead (the mod drops those passed),
        with the same highway choice?"""
        via = [(round(float(a), 5), round(float(b), 5)) for a, b in via]
        return ((round(float(lat1), 5), round(float(lon1), 5)) == self.dest and bool(avoid) == self.avoid
                and len(via) <= len(self.via) and (not via or self.via[-len(via):] == via))

    def locate(self, lat0, lon0):
        """(k, t, d): the car's place on the line (segment k, t along it) and its distance from it (m), searched from a
        little behind the last place found to CONT_AHEAD_M past it, then (not on it there: a car moved on) all the
        rest of the line; None when the line has no segment."""
        n = len(self.lat)
        if n < 2:
            return None
        i0 = max(0, self.pos - CONT_BACK)
        i1 = int(np.searchsorted(self.s, self.s[self.pos] + CONT_AHEAD_M)) + 1
        near = self._nearest(lat0, lon0, i0, min(n - 1, max(i1, i0 + 1)))
        if near[2] <= CONT_NEAR_M or i1 >= n - 1:
            return near
        rest = self._nearest(lat0, lon0, i0, n - 1)
        return rest if rest[2] < near[2] else near

    def _nearest(self, lat0, lon0, i0, i1):
        m = 111320.0
        c = dmath.cos(math.radians(lat0))
        x = ((self.lon[i0:i1 + 1] - lon0 + 540.0) % 360.0 - 180.0) * m * c
        y = (self.lat[i0:i1 + 1] - lat0) * m
        ax, ay, bx, by = x[:-1], y[:-1], x[1:], y[1:]
        dx, dy = bx - ax, by - ay
        l2 = dx * dx + dy * dy
        t = np.clip(-(ax * dx + ay * dy) / np.where(l2 > 0, l2, 1.0), 0.0, 1.0)
        d = dnp.hypot(ax + t * dx, ay + t * dy)
        j = int(np.argmin(d))
        return i0 + j, float(t[j]), float(d[j])

    def rest(self, lat0, lon0):
        """parse()'s answer for the rest of the route from the car (lat0, lon0) on: its points (full detail first,
        detailed()), dist and dur (the router's, by the share left), the steps and legs still ahead with their offsets
        from here; None when the car is not on the line (CONT_NEAR_M): the router is asked then."""
        at = self.locate(lat0, lon0)
        if at is None or at[2] > CONT_NEAR_M:
            return None
        k, t, _ = at
        self.pos = k
        lat = float(self.lat[k] + t * (self.lat[k + 1] - self.lat[k]))
        lon = float(self.lon[k] + t * (self.lon[k + 1] - self.lon[k]))
        full = [(lat, lon)] + list(zip(self.lat[k + 1:].tolist(), self.lon[k + 1:].tolist()))
        s_car = float(self.s[k] + t * (self.s[k + 1] - self.s[k]))
        left = max(0.0, float(self.s[-1]) - s_car)
        off = s_car * self.scale                        # (the router's metres: steps' and legs' offsets)
        out = {"dist": round(left * self.scale, 1),
               "dur": round(self.dur * (left / float(self.s[-1])) if self.s[-1] > 0 else 0.0, 1)}
        pts, detail = detailed(full)
        out["points"] = [[round(a, 6), round(b, 6)] for a, b in pts]
        if detail is not None:
            out["detail"] = round(detail, 1)
            server, _ = detailed(full, SERVER_DETAIL_M, SERVER_MAX_POINTS)
            out["server_points"] = [[round(a, 6), round(b, 6)] for a, b in server]
            out["full_points"] = [[round(a, 6), round(b, 6)] for a, b in full]
        dropped = 0
        if self.legs:
            legs, end = [], 0.0
            for dist, dur in self.legs:
                start, end = end, end + float(dist)
                if end <= off:
                    dropped += 1
                    continue
                if start < off:         # (the leg the car is on: what is left of it)
                    share = (end - off) / float(dist) if dist else 0.0
                    dist, dur = end - off, float(dur) * share
                legs.append([round(float(dist), 1), round(float(dur), 1)])
            if len(legs) > 1:
                out["legs"] = legs
        if self.steps is not None:
            out["steps"] = [dict(st, offset=round(float(st["offset"]) - off, 1), leg=max(1, int(st["leg"]) - dropped))
                            for st in self.steps if float(st["offset"]) >= off - 1.0]
        return out

    def view(self, south, west, north, east, mpp):
        """The route's line inside the box (a margin of a tenth around it), in pieces where it leaves and comes back:
        [[[lat, lon, s_m], ...], ...] (s: metres along the route, the map's done / ahead split), each simplified to
        VIEW_TOL_PER_PX of mpp (metres per screen pixel; SIMPLIFY_M at least) and VIEW_MAX_POINTS in all."""
        if len(self.lat) < 2:
            return []
        my, mx = (north - south) * 0.1, (east - west) * 0.1
        inside = ((self.lat >= south - my) & (self.lat <= north + my)
                  & (self.lon >= west - mx) & (self.lon <= east + mx))
        if not inside.any():
            return []
        # each run of points inside with one point either side (the line crosses the box's edge)
        edge = np.diff(np.concatenate([[0], inside.view(np.int8), [0]]))
        starts, ends = np.flatnonzero(edge == 1), np.flatnonzero(edge == -1)
        runs = [(max(0, int(a) - 1), min(len(self.lat), int(b) + 1)) for a, b in zip(starts, ends)]
        tol = max(SIMPLIFY_M, VIEW_TOL_PER_PX * float(mpp))
        while True:
            pieces = []
            for a, b in runs:
                pts = list(zip(self.lat[a:b].tolist(), self.lon[a:b].tolist(), self.s[a:b].tolist()))
                kept = simplify([(p[0], p[1]) for p in pts], tol) if len(pts) > 2 else [(p[0], p[1]) for p in pts]
                keep = set(kept)
                pieces.append([[round(la, 6), round(lo, 6), round(s, 1)] for la, lo, s in pts if (la, lo) in keep])
            if sum(len(p) for p in pieces) <= VIEW_MAX_POINTS or tol > 1e6:
                return pieces
            tol *= 2


def resample(points, max_points=120, min_step_m=50.0):
    """points [(lat, lon)] (the route, however sparse its vertices are) at even distance steps, for an elevation
    profile: [(lat, lon, dist_m)], the first at 0 and the last at the route's whole length, at most max_points,
    step >= min_step_m. simplify() only keeps vertices at bends, so a long straight climb would else be two points
    and no profile at all (dem.sample wants points spread along it instead). Pure."""
    n = len(points)
    if n == 0:
        return []
    if n == 1:
        return [(points[0][0], points[0][1], 0.0)]
    lat_ref = points[0][0]
    continuous = _unwrap(points)
    xy = [_xy(la, lo, lat_ref) for la, lo in continuous]
    seg = [math.hypot(xy[i + 1][0] - xy[i][0], xy[i + 1][1] - xy[i][1]) for i in range(n - 1)]
    total = sum(seg)
    if total <= 0:
        return [(points[0][0], points[0][1], 0.0)]
    step = max(min_step_m, total / max(1, max_points - 1))
    out = []
    i, done, s = 0, 0.0, 0.0
    while s <= total:
        while i < n - 2 and done + seg[i] < s:
            done += seg[i]
            i += 1
        f = max(0.0, min(1.0, (s - done) / seg[i])) if seg[i] > 0 else 0.0
        la = points[i][0] + f * (points[i + 1][0] - points[i][0])
        lo = continuous[i][1] + f * (continuous[i + 1][1] - continuous[i][1])
        if not -180.0 <= lo <= 180.0:
            lo = (lo + 180.0) % 360.0 - 180.0
        out.append((la, lo, s))
        s += step
    if out[-1][2] < total - 1e-6:
        out.append((points[-1][0], points[-1][1], total))
    return out


def _nonnegative(value, default=0.0):
    return float(value) if type(value) in (int, float) and math.isfinite(value) and value >= 0 else default


def _steps(legs):
    """OSRM maneuvers in leg order, independent of the simplified overview's vertices (GitHub #1075).

    A step's distance/duration run FROM its maneuver to the next. offset is its distance from the route's start;
    leg is one-based, including each leg's depart/arrive steps. Only the first intersection's lanes belong to
    the maneuver; later intersections along the step must not be shown as its turn lanes.
    """
    out, offset, available = [], 0.0, False
    for index, leg in enumerate(legs, 1):
        if not isinstance(leg, dict):
            continue
        raw = leg.get("steps")
        available |= isinstance(raw, list)
        along = 0.0
        for s in raw if isinstance(raw, list) else ():
            if not isinstance(s, dict):
                continue
            distance = _nonnegative(s.get("distance"))
            at = offset + along
            along += distance
            m = s.get("maneuver")
            if not isinstance(m, dict) or not isinstance(m.get("type"), str):
                continue
            try:
                lon, lat = map(float, m["location"][:2])
            except (KeyError, TypeError, ValueError):
                continue
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                continue
            step = {"type": m["type"], "name": s.get("name") if isinstance(s.get("name"), str) else "",
                    "distance": distance, "duration": _nonnegative(s.get("duration")), "leg": index,
                    "offset": round(at, 1), "location": {"lat": round(lat, 6), "lon": round(lon, 6)}}
            if isinstance(m.get("modifier"), str):
                step["modifier"] = m["modifier"]
            if type(m.get("exit")) is int and m["exit"] > 0:
                step["exit"] = m["exit"]
            for key in ("ref", "destinations", "rotary_name", "driving_side"):
                if isinstance(s.get(key), str) and s[key]:
                    step[key] = s[key]
            for src, dst in (("bearing_before", "bearingBefore"), ("bearing_after", "bearingAfter")):
                value = _nonnegative(m.get(src), None)
                if value is not None and value < 360:
                    step[dst] = value
            intersections = s.get("intersections")
            first = intersections[0] if isinstance(intersections, list) and intersections else None
            lanes = first.get("lanes") if isinstance(first, dict) else None
            if isinstance(lanes, list):
                step["lanes"] = [{"valid": lane["valid"],
                                  "indications": [v for v in lane["indications"] if isinstance(v, str)]}
                                 for lane in lanes if isinstance(lane, dict) and type(lane.get("valid")) is bool
                                 and isinstance(lane.get("indications"), list)]
            out.append(step)
        offset += _nonnegative(leg.get("distance"), along)
    return out if available else None


def parse(data):
    """{points: [[lat, lon], ...], dist (m), dur (s)} of an OSRM route response, or raises ValueError. Pure.
    A route too long for MAX_POINTS (detailed): "detail" (m), how far its points stay at full detail (the mod plans
    again before then), "server_points", the server's own denser copy, and "full_points", the whole route at full
    detail for pre-caching it (earthd pops both: never sent to the mod)."""
    if not isinstance(data, dict) or data.get("code") != "Ok" or not data.get("routes"):
        raise ValueError(f"no route ({(data or {}).get('code') if isinstance(data, dict) else 'bad answer'})")
    r = data["routes"][0]
    coords = r["geometry"]["coordinates"]
    pts = [(float(c[1]), float(c[0])) for c in coords]
    full = simplify(pts)
    pts, detail = detailed(full)                        # very long routes: coarser past DETAIL_M
    out = {"points": [[round(a, 6), round(b, 6)] for a, b in pts], "dist": float(r.get("distance") or 0),
           "dur": float(r.get("duration") or 0)}
    if detail is not None:
        out["detail"] = round(detail, 1)
        server, _ = detailed(full, SERVER_DETAIL_M, SERVER_MAX_POINTS)
        out["server_points"] = [[round(a, 6), round(b, 6)] for a, b in server]
        # (and the whole route at full detail: "Pre-cache route" downloads a corridor round it, areas.py; never sent)
        out["full_points"] = [[round(a, 6), round(b, 6)] for a, b in full]
    legs = r.get("legs") or []
    steps = _steps(legs)
    if steps is not None:
        out["steps"] = steps
    if len(legs) > 1:               # (a route through waypoints: each leg's length and time, start to the first ...)
        out["legs"] = [[round(float(g.get("distance") or 0), 1), round(float(g.get("duration") or 0), 1)]
                       for g in legs]
    return out


def valhalla_url(lat0, lon0, lat1, lon1, heading=None):
    a = {"lat": lat0, "lon": lon0} if heading is None else {"lat": lat0, "lon": lon0, "heading": int(heading) % 360}
    q = {"locations": [a, {"lat": lat1, "lon": lon1}], "costing": "auto", "costing_options": {"auto": {"use_highways": 0}}}
    return VALHALLA_URL + urllib.parse.quote(json.dumps(q, separators=(",", ":")))


SHAPE_MAX_CHARS = 2_000_000     # an encoded shape longer than this is refused (~200k points, a 4,000 km drive's)
SHAPE_MAX_SHIFT = 30            # 7 groups of 5 bits: more is no coordinate (an endless varint)


class ValhallaUnavailable(Exception):
    """Valhalla's answer could not be used (malformed, oversized): the normal route, with no "no route" note."""


def decode_polyline(s, precision=6):
    """[(lat, lon)] of an encoded polyline (Valhalla's shape). Raises ValueError when it is cut short, too long, has a
    character outside the encoding's range or an overlong number, or leaves the lat / lon ranges."""
    if not isinstance(s, str) or len(s) > SHAPE_MAX_CHARS:
        raise ValueError("bad shape")
    scale = {5: 1e5, 6: 1e6}.get(precision)     # (exact powers of ten: no C library pow, test_determinism)
    if scale is None:
        raise ValueError("bad precision")
    pts, i, lat, lon = [], 0, 0, 0
    while i < len(s):
        for axis in (0, 1):
            shift = v = 0
            while True:
                if i >= len(s) or shift > SHAPE_MAX_SHIFT:
                    raise ValueError("bad shape")
                b = ord(s[i]) - 63
                if not 0 <= b < 64:
                    raise ValueError("bad shape")
                i += 1
                v |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            d = ~(v >> 1) if v & 1 else v >> 1
            lat, lon = (lat + d, lon) if axis == 0 else (lat, lon + d)
        la, lo = lat / scale, lon / scale
        if not (-90.0 <= la <= 90.0 and -180.0 <= lo <= 180.0):
            raise ValueError("bad shape")
        pts.append((la, lo))
    return pts


def parse_valhalla(data):
    """parse()'s answer for a Valhalla route ({"trip": {"legs": [{"shape"}], "summary": {"length" km, "time" s}}}), or
    raises ValueError. Pure."""
    trip = data.get("trip") if isinstance(data, dict) else None
    if isinstance(data, dict) and ("error_code" in data or "error" in data) and trip is None:
        raise ValueError("no route (valhalla)")        # (its "no path" answers: error_code 442 and the like)
    if not isinstance(trip, dict):
        raise ValhallaUnavailable("no trip in the answer")
    if trip.get("status", 0) != 0 or not trip.get("legs"):
        raise ValueError("no route (valhalla)")
    sm = trip.get("summary")
    leg = trip["legs"][0] if isinstance(trip["legs"], list) else None
    if not isinstance(sm, dict) or not isinstance(leg, dict) or not isinstance(leg.get("shape"), str) \
            or not isinstance(sm.get("length", 0), (int, float)):
        raise ValhallaUnavailable("malformed trip")
    try:
        pts = decode_polyline(leg["shape"])
    except ValueError as e:
        raise ValhallaUnavailable(str(e)) from None
    if len(pts) < 2:
        raise ValhallaUnavailable("shape of under two points")
    out = parse({"code": "Ok", "routes": [{"distance": float(sm.get("length") or 0) * 1000, "duration": sm.get("time"),
                                           "geometry": {"coordinates": [[lo, la] for la, lo in pts]}}]})
    steps = valhalla_steps(leg.get("maneuvers"), pts)
    if steps is not None:
        out["steps"] = steps
    return out


# Valhalla's maneuver types as OSRM's (type, modifier): the GPS's turn-by-turn reads OSRM's steps (_steps)
_VALHALLA_TYPES = {
    1: ("depart", None), 2: ("depart", "right"), 3: ("depart", "left"),
    4: ("arrive", None), 5: ("arrive", "right"), 6: ("arrive", "left"),
    7: ("new name", "straight"), 8: ("continue", "straight"),
    9: ("turn", "slight right"), 10: ("turn", "right"), 11: ("turn", "sharp right"), 12: ("turn", "uturn"),
    13: ("turn", "uturn"), 14: ("turn", "sharp left"), 15: ("turn", "left"), 16: ("turn", "slight left"),
    17: ("on ramp", "straight"), 18: ("on ramp", "right"), 19: ("on ramp", "left"),
    20: ("off ramp", "slight right"), 21: ("off ramp", "slight left"),
    22: ("fork", "straight"), 23: ("fork", "slight right"), 24: ("fork", "slight left"),
    25: ("merge", "straight"), 26: ("roundabout", None), 27: ("exit roundabout", None),
    37: ("merge", "slight right"), 38: ("merge", "slight left"),
}


def valhalla_steps(maneuvers, pts):
    """_steps' list (one leg) from a Valhalla leg's maneuvers (length km, time s, begin_shape_index into pts, the
    decoded shape), or None without them. Pure."""
    if not isinstance(maneuvers, list):
        return None
    out, offset = [], 0.0
    for m in maneuvers:
        if not isinstance(m, dict):
            continue
        distance = _nonnegative(m.get("length")) * 1000.0
        at = offset
        offset += distance
        kind = _VALHALLA_TYPES.get(m.get("type"), ("continue", None))
        k = m.get("begin_shape_index")
        if type(k) is not int or not 0 <= k < len(pts):
            continue
        lat, lon = pts[k]
        names = m.get("street_names")
        step = {"type": kind[0], "name": names[0] if isinstance(names, list) and names and isinstance(names[0], str)
                else "", "distance": round(distance, 1), "duration": _nonnegative(m.get("time")), "leg": 1,
                "offset": round(at, 1), "location": {"lat": round(lat, 6), "lon": round(lon, 6)}}
        if kind[1]:
            step["modifier"] = kind[1]
        if kind[0] == "roundabout" and type(m.get("roundabout_exit_count")) is int and m["roundabout_exit_count"] > 0:
            step["exit"] = m["roundabout_exit_count"]
        out.append(step)
    return out


def via_points(raw):
    """A route message's via ([[lat, lon], ...]) as [(lat, lon)]: the valid coordinates, at most MAX_VIA. Pure."""
    out = []
    for p in raw if isinstance(raw, (list, tuple)) else ():
        try:
            la, lo = float(p[0]), float(p[1])
        except (TypeError, ValueError, IndexError, KeyError):
            continue
        if -90.0 <= la <= 90.0 and -180.0 <= lo <= 180.0:
            out.append((la, lo))
    return out[:MAX_VIA]


def plan(lat0, lon0, lat1, lon1, net=None, bearing=None, via=(), avoid_highways=False):
    """The road route from (lat0, lon0) to (lat1, lon1) (blocking) through via [(lat, lon)] in order, starting the way
    bearing points if it can (else without it). avoid_highways (only without via): Valhalla's route without
    motorways, {..., "avoided": True}; without its answer the normal route, "avoided": False. Raises
    netfetch.FetchError or ValueError."""
    net = net if net is not None else netfetch.default_fetcher()
    avoid_highways = avoid_highways and not via
    avoided = None          # (None: Valhalla not reached, the normal route without a "no route" note)
    for b in ([bearing, None] if bearing is not None else [None]) if avoid_highways else []:
        try:
            body = net.get(valhalla_url(lat0, lon0, lat1, lon1, b), kind="demand").body
            try:
                data = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as e:
                raise ValhallaUnavailable(f"not JSON: {e}") from None
            try:
                r = parse_valhalla(data)
            except (TypeError, KeyError, AttributeError, IndexError, OverflowError) as e:
                raise ValhallaUnavailable(f"malformed answer: {type(e).__name__}") from None
            return dict(r, avoided=True)
        except ValhallaUnavailable:     # (a malformed answer: the normal route, no "no route" note)
            avoided = None
            break
        except ValueError:      # (no route that way: again without the heading, then the normal route)
            avoided = False
        except netfetch.FetchError:     # (the service down or slow: straight to the normal route, asked once)
            avoided = None
            break
    r = _osrm(lat0, lon0, lat1, lon1, net, bearing, via)
    return dict(r, avoided=avoided) if avoid_highways else r


def _osrm(lat0, lon0, lat1, lon1, net, bearing, via=()):
    if bearing is not None:
        try:
            return parse(json.loads(net.get(url(lat0, lon0, lat1, lon1, bearing, via), kind="demand",
                                            max_bytes=OSRM_MAX_BYTES).body.decode("utf-8")))
        except (ValueError, netfetch.FetchFailed) as e:   # no road that way near the start (OSRM: 400 NoSegment,
            if isinstance(e, netfetch.FetchFailed) and (    # a car across a field): any direction. An answer too
                    e.status != 400 or isinstance(e, netfetch.TooLarge)):    # large: the route fails, not asked again
                raise
    return parse(json.loads(net.get(url(lat0, lon0, lat1, lon1, via=via), kind="demand",
                                    max_bytes=OSRM_MAX_BYTES).body.decode("utf-8")))
