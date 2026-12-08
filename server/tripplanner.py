"""The trip planner (the user, 2026-12-05: "a separate app with a world map. Click points on map, it checks if the route
is existing and shows the route. You click download and once it downloads ingame you click the pre downloaded route"):
a page in the browser, served by a world server started without the game, where a road trip is picked on a world map,
planned with the GPS's router (routing.plan: the same route the game would drive), estimated and saved as a pre-cached
route (areas.Areas.add_route, with its trip: where it starts and its stops, areas.check_trip), then downloaded in fast
mode (every core; each host's own limits still apply). The game lists it with its other pre-cached areas, and its
"Start" and "Drive" buttons teleport there and set the GPS to it (EarthMap.vue).

Started with --trip-planner PORT (earthargs): the app runs it as BeamNG.Earth.exe --no-game -- --trip-planner 47620
(the downloader .bat), the server alone; the page opens in the default browser.

Headless, nobody presses "Fast" when a host's day is used up and the area waits ("waiting for tomorrow": fast mode ends,
areas._fast_end): the next area due is set fast again every AUTO_FAST_S (fast_next), unless a game is connected (fast
mode pauses the game).

HTTP: a small HTTP/1.1 server on asyncio streams (no new dependency), on 127.0.0.1 only. A web page anywhere could post
to it, so the API answers only with the run's token (the page carries it in a header a cross-site request cannot set
without a preflight this server never answers), a Host of 127.0.0.1 or localhost at its port (DNS rebinding) and, when
the browser sends one, an Origin of the page's own. The page loads Leaflet from cdnjs and the map from OpenStreetMap's
tile servers (its attribution shown)."""
import asyncio
import functools
import json
import logging
import math
import os
import secrets
import shutil
import time
import urllib.parse
import webbrowser

import areas as areasmod
import netfetch
import routing
import tripplanner_page

log = logging.getLogger("earthd.tripplanner")

DEFAULT_PORT = 47620
MAX_BODY = 256 * 1024           # bytes of a request's body (the points of a route: a few hundred bytes)
MAX_HEAD = 16 * 1024            # bytes of its request line and headers
READ_S = 20.0                   # s a request may take to arrive
ROUTES_KEPT = 8                 # planned routes kept for their estimate and download (the latest)
AUTO_FAST_S = 30.0              # s between looks for an area to set fast (fast_next)
RATE_WAIT_MAX_S = 30.0          # a rate-limited route asked again after the host's wait, at most this long
MAX_POINTS = routing.MAX_VIA + 2    # the start, the stops, the destination
HALVES = (402.0, 805.0, 1609.0, 3219.0)     # the widths each side offered (the in-game map's ROUTE_WIDTHS)
STATUS = {200: "OK", 400: "Bad Request", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed",
          408: "Request Timeout", 413: "Payload Too Large", 500: "Internal Server Error"}
CSP = ("default-src 'none'; script-src 'self' https://cdnjs.cloudflare.com; "
       "style-src 'self' 'unsafe-inline' https://cdnjs.cloudflare.com; "
       "img-src 'self' data: https://tile.openstreetmap.org https://cdnjs.cloudflare.com; connect-src 'self'; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class BadRequest(Exception):
    def __init__(self, status, text):
        super().__init__(text)
        self.status = status


def parse_points(raw):
    """A route's points from the page ([{lat, lon, name?}] or [[lat, lon]]): [(lat, lon, name)], 2 .. MAX_POINTS
    of them; ValueError otherwise. Pure."""
    if not isinstance(raw, list) or not 2 <= len(raw) <= MAX_POINTS:
        raise ValueError(f"a route needs 2 to {MAX_POINTS} points")
    out = []
    for p in raw:
        if isinstance(p, dict):
            lat, lon, name = p.get("lat"), p.get("lon"), p.get("name")
        elif isinstance(p, (list, tuple)) and len(p) >= 2:
            lat, lon, name = p[0], p[1], (p[2] if len(p) > 2 else "")
        else:
            raise ValueError("not a place")
        lat, lon = float(lat), float(lon)
        if not (math.isfinite(lat) and math.isfinite(lon) and -85.0 < lat < 85.0 and -180.0 <= lon <= 180.0):
            raise ValueError("a point is not on the map")
        out.append((lat, lon, str(name)[:areasmod.TRIP_NAME_MAX] if isinstance(name, str) else ""))
    return out


def trip_of(points):
    """The trip a planned route keeps (areas.check_trip): its first point the start, the rest its stops and the
    destination. Pure."""
    return areasmod.check_trip({"start": [points[0][0], points[0][1]],
                                "stops": [[la, lo, name] for la, lo, name in points[1:]]})


def mode_of(world):
    return "world" if world else areasmod.DEFAULT_MODE


class Planner:
    """The trip planner of one server (earthd.Server: areas, connections; net: its netfetch.Fetcher)."""

    def __init__(self, server, net, cache_dir, port=DEFAULT_PORT, open_browser=True):
        self.s = server
        self.net = net
        self.cache_dir = cache_dir
        self.port = int(port)
        self.open_browser = open_browser
        self.token = secrets.token_urlsafe(24)
        self.routes = {}            # id -> {"lat", "lon", "trip", "km", "dur"}
        self.next_id = 1
        self.auto_fast = True
        self.server = None
        self._tasks = []

    # --- the HTTP side ---------------------------------------------------------------------------------
    async def start(self):
        self.server = await asyncio.start_server(self._client, "127.0.0.1", self.port)
        self.port = self.server.sockets[0].getsockname()[1]
        url = self.url()
        log.info("trip planner: %s", url)
        print(f"[BeamNG.Earth] Trip planner: {url}  (keep this window open while it downloads)", flush=True)
        self._tasks.append(asyncio.create_task(self._auto_fast_loop()))
        if self.open_browser:
            asyncio.get_running_loop().run_in_executor(None, _open, url)
        return self

    def url(self):
        return f"http://127.0.0.1:{self.port}/"

    def close(self):
        for t in self._tasks:
            t.cancel()
        if self.server is not None:
            self.server.close()

    async def _client(self, reader, writer):
        try:
            try:
                head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), READ_S)
            except asyncio.LimitOverrunError:
                raise BadRequest(413, "headers too large") from None
            except (asyncio.IncompleteReadError, asyncio.TimeoutError):
                return
            if len(head) > MAX_HEAD:
                raise BadRequest(413, "headers too large")
            lines = head.decode("latin-1").split("\r\n")
            try:
                method, target, _ = lines[0].split(" ", 2)
            except ValueError:
                raise BadRequest(400, "bad request line") from None
            headers = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            n = int(headers.get("content-length") or 0)
            if n < 0 or n > MAX_BODY:
                raise BadRequest(413, "body too large")
            body = await asyncio.wait_for(reader.readexactly(n), READ_S) if n else b""
            status, ctype, data, extra = await self.handle(method, target, headers, body)
        except BadRequest as e:
            status, ctype, data, extra = e.status, "application/json", _json({"ok": False, "error": str(e)}), {}
        except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError):
            writer.close()
            return
        except Exception as e:      # (a bug: said, the page gets an error)
            log.exception("trip planner")
            status, ctype, data, extra = 500, "application/json", _json({"ok": False, "error": type(e).__name__}), {}
        hdr = [f"HTTP/1.1 {status} {STATUS.get(status, 'Error')}", f"Content-Type: {ctype}",
               f"Content-Length: {len(data)}", "Connection: close", "Cache-Control: no-store",
               "X-Content-Type-Options: nosniff", "Referrer-Policy: strict-origin-when-cross-origin"]
        hdr += [f"{k}: {v}" for k, v in extra.items()]
        try:
            writer.write(("\r\n".join(hdr) + "\r\n\r\n").encode("latin-1") + data)
            await writer.drain()
        except ConnectionError:
            pass
        finally:
            writer.close()

    def _host_ok(self, headers):
        return headers.get("host", "").lower() in (f"127.0.0.1:{self.port}", f"localhost:{self.port}")

    def _origin_ok(self, headers):
        origin = headers.get("origin")
        return origin is None or origin.lower() in (f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}")

    async def handle(self, method, target, headers, body):
        """(status, content type, body bytes, extra headers) of one request."""
        if not self._host_ok(headers):
            raise BadRequest(403, "wrong host")
        path = urllib.parse.urlsplit(target).path
        if path in ("/", "/index.html"):
            if method != "GET":
                raise BadRequest(405, "GET only")
            page = tripplanner_page.PAGE.replace("{{TOKEN}}", self.token)
            return 200, "text/html; charset=utf-8", page.encode("utf-8"), {"Content-Security-Policy": CSP}
        if path == "/app.js":
            return 200, "text/javascript; charset=utf-8", tripplanner_page.APP_JS.encode("utf-8"), {}
        if not path.startswith("/api/"):
            raise BadRequest(404, "not found")
        if headers.get("x-trip-token") != self.token or not self._origin_ok(headers):
            raise BadRequest(403, "not this page's request")
        name = path[len("/api/"):]
        if name == "status" and method == "GET":
            return 200, "application/json", _json(self.status()), {}
        if name == "arealine" and method == "GET":         # a saved route's whole line (the list draws previews)
            aid = urllib.parse.parse_qs(urllib.parse.urlsplit(target).query).get("id", [""])[0]
            return 200, "application/json", _json(self.area_line(aid)), {}
        if method != "POST":
            raise BadRequest(405, "POST only")
        try:
            msg = json.loads(body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, ValueError):
            raise BadRequest(400, "not JSON") from None
        if not isinstance(msg, dict):
            raise BadRequest(400, "not an object")
        fn = {"route": self.api_route, "estimate": self.api_estimate, "download": self.api_download,
              "cmd": self.api_cmd, "search": self.api_search, "autofast": self.api_autofast}.get(name)
        if fn is None:
            raise BadRequest(404, "no such call")
        return 200, "application/json", _json(await fn(msg)), {}

    # --- the API ------------------------------------------------------------------------------------------
    def status(self):
        out = {"ok": True, "areas": [], "fast": "", "cacheDir": os.path.abspath(self.cache_dir),
               "autoFast": self.auto_fast, "maxPoints": MAX_POINTS, "halves": list(HALVES),
               "game": bool(getattr(self.s, "connections", None))}
        a = getattr(self.s, "areas", None)
        if a is not None:
            out.update(a.message())
        else:
            out["error"] = "saved areas need the download cache"
        try:
            du = shutil.disk_usage(self.cache_dir)
            out["freeBytes"], out["totalBytes"] = int(du.free), int(du.total)
        except OSError:
            pass
        return out

    def area_line(self, aid):
        """{ok, points: [[lat, lon]...]}: saved route aid's whole line (its corridor's, areas.py keeps it)."""
        areas = getattr(self.s, "areas", None)
        if areas is None:
            return {"ok": False, "error": "no saved areas"}
        with areas.lock:
            a = next((x for x in areas.areas if x["id"] == aid), None)
            route = a.get("route") if a else None
            if not route:
                return {"ok": False, "error": "no such route"}
            return {"ok": True, "points": [[round(la, 6), round(lo, 6)] for la, lo in zip(route["lat"], route["lon"])]}

    async def api_route(self, msg):
        """{points} -> {ok, id, points (the line to draw), km, dur, error?}: planned with the GPS's router."""
        try:
            pts = parse_points(msg.get("points"))
        except (TypeError, ValueError) as e:
            return {"ok": False, "error": str(e)}
        (lat0, lon0, _), (lat1, lon1, _) = pts[0], pts[-1]
        via = [(la, lo) for la, lo, _ in pts[1:-1]]
        loop = asyncio.get_running_loop()
        r = None
        for attempt in range(2):
            try:
                r = await loop.run_in_executor(None, functools.partial(
                    routing.plan, lat0, lon0, lat1, lon1, self.net, None, via, False))
                break
            except netfetch.RateLimited as e:
                if attempt:
                    return {"ok": False, "error": "the routing service is busy: try again in a minute"}
                await asyncio.sleep(min(RATE_WAIT_MAX_S, float(getattr(e, "retry_after", None) or 5.0)))
            except Exception as e:      # (offline, no road there, a bad answer)
                return {"ok": False, "error": _route_error(e)}
        full = r.get("full_points") or r["points"]
        rid = f"r{self.next_id}"
        self.next_id += 1
        self.routes[rid] = {"lat": [p[0] for p in full], "lon": [p[1] for p in full], "trip": trip_of(pts),
                            "km": float(r.get("dist") or 0.0) / 1000.0, "dur": float(r.get("dur") or 0.0)}
        for old in list(self.routes)[:-ROUTES_KEPT]:
            del self.routes[old]
        # (the line drawn: the whole route at full detail; Leaflet simplifies it for each zoom, the line as sharp as
        # the zoom shows at any distance, as the GPS's own copy past its first stretch is not)
        return {"ok": True, "id": rid, "points": [[round(a, 6), round(b, 6)] for a, b in full],
                "km": round(self.routes[rid]["km"], 1), "dur": round(self.routes[rid]["dur"])}

    def _route(self, msg):
        r = self.routes.get(str(msg.get("id")))
        if r is None:
            raise BadRequest(400, "plan the route again")
        try:
            half = float(msg.get("half"))
        except (TypeError, ValueError):
            raise BadRequest(400, "a width") from None
        return r, half, mode_of(msg.get("world") is True)

    async def api_estimate(self, msg):
        """{id, half, world} -> the estimate (areas.Areas.plan_route): size, downloads, days."""
        areas = getattr(self.s, "areas", None)
        if areas is None:
            return {"ok": False, "error": "saved areas need the download cache"}
        r, half, mode = self._route(msg)
        out = await asyncio.get_running_loop().run_in_executor(
            None, areas.plan_route, r["lat"], r["lon"], half, mode)
        out["id"] = msg.get("id")
        return out

    async def api_download(self, msg):
        """{id, half, world, name} -> {ok, area | error}: saved (its trip with it) and started in fast mode."""
        areas = getattr(self.s, "areas", None)
        if areas is None:
            return {"ok": False, "error": "saved areas need the download cache"}
        r, half, mode = self._route(msg)
        name = str(msg.get("name") or "").strip()[:areasmod.NAME_MAX]
        fast = not bool(getattr(self.s, "connections", None))      # (a game connected: fast would pause it)
        ok, info = await asyncio.get_running_loop().run_in_executor(None, functools.partial(
            areas.add_route, r["lat"], r["lon"], half, name, mode, fast, trip=r["trip"]))
        if ok:
            log.info("trip planner: %s saved (%.0f km, %.0f m each side, %s)", info, r["km"], half, mode)
        return {"ok": bool(ok), ("area" if ok else "error"): info}

    async def api_cmd(self, msg):
        """{area, op: pause | resume | delete | fast | slow} -> {ok}."""
        areas = getattr(self.s, "areas", None)
        area, op = msg.get("area"), msg.get("op")
        if areas is None or not isinstance(area, str) or op not in ("pause", "resume", "delete", "fast", "slow"):
            return {"ok": False, "error": "no such area or command"}
        ok = await asyncio.get_running_loop().run_in_executor(None, areas.command, area, op)
        return {"ok": bool(ok)}

    async def api_autofast(self, msg):
        """{on} -> {ok, autoFast}: whether the next area due is set fast by itself (fast_next)."""
        self.auto_fast = msg.get("on") is True
        return {"ok": True, "autoFast": self.auto_fast}

    async def api_search(self, msg):
        """{q} -> {ok, results: [{name, detail, lat, lon}]}: the in-game map's place search (geocode.search, as on
        Enter: Nominatim allows no search-as-you-type)."""
        q = str(msg.get("q") or "")[:200]
        try:
            import geocode
            res = await asyncio.get_running_loop().run_in_executor(None, functools.partial(
                geocode.search, q, None, None, self.net, None, True))
        except Exception as e:
            return {"ok": False, "error": "the place search did not answer (offline?)"
                    if isinstance(e, netfetch.FetchError) else f"{type(e).__name__}: {e}"[:200], "results": []}
        return {"ok": True, "results": [{k: r.get(k) for k in ("name", "detail", "lat", "lon")} for r in res[:8]]}

    # --- fast mode while nobody watches ---------------------------------------------------------------------
    def fast_next(self, now=None):
        """The next area due (not done, not paused, not waiting for a host's next day) set fast when none runs fast,
        no game is connected and auto fast is on: its id, else None."""
        areas = getattr(self.s, "areas", None)
        if not self.auto_fast or areas is None or areas.fast_id is not None or getattr(self.s, "connections", None):
            return None
        now = time.monotonic() if now is None else now
        with areas.lock:
            a = next((x for x in areas.areas if not x["complete"] and not x["paused"] and x["state"] != "waiting"
                      and x.get("retry_at", 0.0) <= now), None)
        if a is None or not areas.command(a["id"], "fast"):
            return None
        log.info("trip planner: %s set fast (nobody watching)", a["id"])
        return a["id"]

    async def _auto_fast_loop(self):
        loop = asyncio.get_running_loop()
        while True:
            try:
                await loop.run_in_executor(None, self.fast_next)
            except Exception:
                log.exception("trip planner: fast mode")
            await asyncio.sleep(AUTO_FAST_S)


def _route_error(e):
    if isinstance(e, ValueError):
        return "no road route between those points"
    if isinstance(e, netfetch.FetchError):
        return "the routing service did not answer (offline?)"
    return f"{type(e).__name__}: {e}"[:200]


def _json(obj):
    return json.dumps(obj, separators=(",", ":")).encode("utf-8")


def _open(url):
    try:
        webbrowser.open(url)
    except Exception as e:          # (no browser: the URL is in the console)
        log.info("trip planner: no browser opened (%s): open %s", e, url)
