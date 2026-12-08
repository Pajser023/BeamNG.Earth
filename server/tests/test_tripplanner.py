"""The trip planner (tripplanner.py): its page and API over a real socket, the API's guards (token, Host, Origin), the
route planned with routing.plan and kept at full detail for the estimate and the download, the trip saved with it, and
fast mode set again while nobody watches (2026-12-05: "a separate app with a world map ... click download and once it
downloads ingame you click the pre downloaded route")."""
import asyncio
import json
import sys
import threading
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import areas as areasmod  # noqa: E402
import netfetch  # noqa: E402
import routing  # noqa: E402
import tripplanner  # noqa: E402
import tripplanner_page  # noqa: E402


class StubAreas:
    def __init__(self):
        self.lock = threading.RLock()
        self.areas = []
        self.fast_id = None
        self.calls = []

    def message(self):
        return {"areas": [dict(a) for a in self.areas], "fast": self.fast_id or ""}

    def plan_route(self, lats, lons, half, mode):
        self.calls.append(("plan_route", len(lats), half, mode))
        return {"ok": True, "km2": 12.0, "items": 10, "missing": 10, "downloadBytes": 1e6, "diskBytes": 2e6,
                "seconds": 60, "days": 0.1, "hosts": [], "excluded": [], "km": 3.0}

    def add_route(self, lats, lons, half, name, mode, fast, trip=None):
        self.calls.append(("add_route", len(lats), half, name, mode, fast, trip))
        return True, "a1"

    def command(self, aid, op):
        self.calls.append(("command", aid, op))
        if op == "fast":
            self.fast_id = aid
        return True


async def request(port, method, path, body=None, token=None, host=None, origin=None):
    r, w = await asyncio.open_connection("127.0.0.1", port)
    data = b"" if body is None else json.dumps(body).encode()
    head = [f"{method} {path} HTTP/1.1", f"Host: {host or f'127.0.0.1:{port}'}", f"Content-Length: {len(data)}"]
    if token:
        head.append(f"X-Trip-Token: {token}")
    if origin:
        head.append(f"Origin: {origin}")
    w.write(("\r\n".join(head) + "\r\n\r\n").encode() + data)
    await w.drain()
    raw = await r.read()
    w.close()
    head, _, payload = raw.partition(b"\r\n\r\n")
    lines = head.decode().split("\r\n")
    headers = {k.lower(): v.strip() for k, v in (ln.split(":", 1) for ln in lines[1:])}
    return int(lines[0].split()[1]), headers, payload


class PointsTest(unittest.TestCase):
    def test_points_and_trip(self):
        pts = tripplanner.parse_points([{"lat": 38.72, "lon": -9.14, "name": "Lisbon"}, [40.4, -3.7],
                                        {"lat": 44.8, "lon": 20.46, "name": "Belgrade"}])
        self.assertEqual(pts[0], (38.72, -9.14, "Lisbon"))
        self.assertEqual(pts[1], (40.4, -3.7, ""))
        trip = tripplanner.trip_of(pts)
        self.assertEqual(trip, {"start": [38.72, -9.14], "stops": [[40.4, -3.7, ""], [44.8, 20.46, "Belgrade"]]})
        for bad in ([], [[1, 2]], [[1, 2], [91, 0]], [[1, 2], ["x", 0]], [[1, 2]] * (tripplanner.MAX_POINTS + 1),
                    "nope"):
            with self.assertRaises((ValueError, TypeError), msg=bad):
                tripplanner.parse_points(bad)


class PlannerTest(unittest.TestCase):
    def setUp(self):
        self.plan = routing.plan
        self.areas = StubAreas()
        self.server = types.SimpleNamespace(areas=self.areas, connections=set())
        self.asked = []

        def plan(lat0, lon0, lat1, lon1, net=None, bearing=None, via=(), avoid=False):
            self.asked.append((lat0, lon0, lat1, lon1, list(via)))
            return {"points": [[lat0, lon0], [lat1, lon1]], "dist": 3000.0, "dur": 180.0,
                    "full_points": [[lat0, lon0], [(lat0 + lat1) / 2, (lon0 + lon1) / 2], [lat1, lon1]]}
        routing.plan = plan

    def tearDown(self):
        routing.plan = self.plan

    def run_with(self, fn):
        async def go():
            p = await tripplanner.Planner(self.server, None, ".", 0, open_browser=False).start()
            try:
                return await fn(p)
            finally:
                p.close()
        return asyncio.run(go())

    def test_page_and_guards(self):
        async def fn(p):
            st, h, body = await request(p.port, "GET", "/")
            self.assertEqual(st, 200)
            self.assertIn(p.token.encode(), body)
            self.assertIn("default-src 'none'", h["content-security-policy"])
            st, _, body = await request(p.port, "GET", "/app.js")
            self.assertEqual(st, 200)
            self.assertIn(b"X-Trip-Token", body)
            # the API: the page's token, its host, its origin
            self.assertEqual((await request(p.port, "GET", "/api/status"))[0], 403)
            self.assertEqual((await request(p.port, "GET", "/api/status", token="wrong"))[0], 403)
            self.assertEqual((await request(p.port, "GET", "/api/status", token=p.token, host="evil.example"))[0], 403)
            self.assertEqual((await request(p.port, "GET", "/", host=f"rebind.example:{p.port}"))[0], 403)
            self.assertEqual((await request(p.port, "POST", "/api/cmd", {"area": "a1", "op": "delete"}, token=p.token,
                                            origin="https://evil.example"))[0], 403)
            self.assertEqual(self.areas.calls, [], "nothing done for a refused request")
            st, _, body = await request(p.port, "GET", "/api/status", token=p.token, origin=f"http://127.0.0.1:{p.port}")
            self.assertEqual(st, 200)
            s = json.loads(body)
            self.assertTrue(s["ok"])
            self.assertEqual(s["maxPoints"], routing.MAX_VIA + 2)
            self.assertIn("freeBytes", s)
            self.assertEqual((await request(p.port, "POST", "/api/nope", {}, token=p.token))[0], 404)
            self.assertEqual((await request(p.port, "GET", "/api/route", token=p.token))[0], 405)
        self.run_with(fn)

    def test_route_estimate_download(self):
        async def fn(p):
            pts = [{"lat": 38.72, "lon": -9.14, "name": "Lisbon"}, {"lat": 40.42, "lon": -3.70, "name": ""},
                   {"lat": 44.82, "lon": 20.46, "name": "Belgrade"}]
            st, _, body = await request(p.port, "POST", "/api/route", {"points": pts}, token=p.token)
            r = json.loads(body)
            self.assertTrue(r["ok"], r)
            self.assertEqual(self.asked, [(38.72, -9.14, 44.82, 20.46, [(40.42, -3.70)])], "the stops as the via")
            self.assertEqual((r["km"], r["dur"]), (3.0, 180))
            self.assertEqual(len(r["points"]), 3, "the line drawn: the whole route at full detail")
            st, _, body = await request(p.port, "POST", "/api/estimate", {"id": r["id"], "half": 805, "world": False},
                                        token=p.token)
            self.assertTrue(json.loads(body)["ok"])
            self.assertEqual(self.areas.calls[-1], ("plan_route", 3, 805.0, "data"), "the full-detail line estimated")
            st, _, body = await request(p.port, "POST", "/api/download",
                                        {"id": r["id"], "half": 402, "world": True, "name": "Road trip"}, token=p.token)
            self.assertEqual(json.loads(body), {"ok": True, "area": "a1"})
            call = self.areas.calls[-1]
            self.assertEqual(call[:6], ("add_route", 3, 402.0, "Road trip", "world", True))
            self.assertEqual(call[6], {"start": [38.72, -9.14],
                                       "stops": [[40.42, -3.7, ""], [44.82, 20.46, "Belgrade"]]})
            # a route not planned (or forgotten): asked to plan again
            st, _, body = await request(p.port, "POST", "/api/download", {"id": "r99", "half": 402}, token=p.token)
            self.assertEqual(st, 400)
            # bad points, and the router's refusal
            st, _, body = await request(p.port, "POST", "/api/route", {"points": [[1, 2]]}, token=p.token)
            self.assertFalse(json.loads(body)["ok"])

            def no_route(*a, **k):
                raise ValueError("no route (NoRoute)")
            routing.plan = no_route
            st, _, body = await request(p.port, "POST", "/api/route", {"points": pts[:2]}, token=p.token)
            self.assertEqual(json.loads(body)["error"], "no road route between those points")

            def offline(*a, **k):
                raise netfetch.FetchFailed("down")
            routing.plan = offline
            st, _, body = await request(p.port, "POST", "/api/route", {"points": pts[:2]}, token=p.token)
            self.assertIn("did not answer", json.loads(body)["error"])
        self.run_with(fn)

    def test_a_game_connected_gets_no_fast_download(self):
        self.server.connections = {object()}

        async def fn(p):
            st, _, body = await request(p.port, "POST", "/api/route",
                                        {"points": [[38.7, -9.1], [40.4, -3.7]]}, token=p.token)
            rid = json.loads(body)["id"]
            await request(p.port, "POST", "/api/download", {"id": rid, "half": 805}, token=p.token)
            self.assertIs(self.areas.calls[-1][5], False, "fast mode would pause the connected game")
        self.run_with(fn)

    def test_fast_next(self):
        p = tripplanner.Planner(self.server, None, ".", 0, open_browser=False)
        a = self.areas
        a.areas = [{"id": "a1", "complete": True, "paused": False, "state": "done", "retry_at": 0.0},
                   {"id": "a2", "complete": False, "paused": True, "state": "paused", "retry_at": 0.0},
                   {"id": "a3", "complete": False, "paused": False, "state": "waiting", "retry_at": 1e9},
                   {"id": "a4", "complete": False, "paused": False, "state": "queued", "retry_at": 50.0}]
        self.assertIsNone(p.fast_next(now=10.0), "a4 is not due yet, a3 waits for tomorrow")
        self.assertEqual(p.fast_next(now=60.0), "a4")
        self.assertIsNone(p.fast_next(now=60.0), "one runs fast already")
        a.fast_id = None
        p.auto_fast = False
        self.assertIsNone(p.fast_next(now=60.0), "switched off on the page")
        p.auto_fast = True
        self.server.connections = {object()}
        self.assertIsNone(p.fast_next(now=60.0), "a game connected: fast mode would pause it")


class TripStoredTest(unittest.TestCase):
    def test_check_trip(self):
        t = areasmod.check_trip({"start": [38.7, -9.1], "stops": [[44.8, 20.4, "Belgrade"], [45.2, 19.8]]})
        self.assertEqual(t, {"start": [38.7, -9.1], "stops": [[44.8, 20.4, "Belgrade"], [45.2, 19.8, ""]]})
        for bad in (None, {}, {"start": [1, 2], "stops": []}, {"start": [1, 2], "stops": [[95, 0]]},
                    {"start": [1, 2], "stops": [[1, 2]] * (areasmod.TRIP_MAX_STOPS + 1)},
                    {"start": "x", "stops": [[1, 2]]}):
            self.assertIsNone(areasmod.check_trip(bad), bad)


class PageTest(unittest.TestCase):
    def test_outside_scripts_are_pinned(self):
        # every script and stylesheet the page loads from outside carries its integrity hash (SRI): a changed file on
        # the CDN is refused by the browser instead of running on a page that can start downloads
        import re
        tags = re.findall(r"<(?:script|link)\b[^>]*\b(?:src|href)=\"https?://[^>]*>", tripplanner_page.PAGE)
        self.assertTrue(tags)
        for tag in tags:
            self.assertRegex(tag, r'integrity="sha(256|384|512)-[A-Za-z0-9+/=]+"', tag)
            self.assertIn("crossorigin", tag)


if __name__ == "__main__":
    unittest.main()
