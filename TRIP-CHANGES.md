# BeamNG.Earth trip build changes (rebased onto upstream dev)

Unofficial changes on top of BeamNG.Earth's `dev` branch at commit `fefeaa7bb3d2c25e45906df74135fd23f5d65119`
(2026-12-07, after 1.11.2-beta). `trip-changes.patch` holds all of them as one diff against that commit
(`git checkout fefeaa7 && git apply trip-changes.patch`).

Rebase notes (from the 1.11.0-beta version of this patch, 2026-12-07):
- `gps.lua`: the reset of route progress on a new route is upstream's own (2c8a026, `progress, progressS = 1, nil`);
  this patch no longer adds its own copy.
- `server/tests/test_routing.py`: imports merged (upstream's gzip/json/threading plus this patch's math).
- `ContinuationTest.test_rest_from_the_car` fixed: its legs now split at the test route's stop (full[3000]); before,
  a made-up 1.5e6 m boundary disagreed with where the stop is, so the test failed on every base.

## GPS and autodrive on long routes
- `server/routing.py`: a route too long for 6,000 points keeps its first 150 km at full detail (4 m) and simplifies
  only the rest (`detailed`). The server keeps a denser copy for prediction and prefetch, and the whole route at full
  detail (`Continuation`).
- `gps.lua`: re-plans 30 km before the full-detail stretch ends (`M.refine`). `server/earthd.py` answers that refresh
  from its own full-detail copy instead of the online router (no request that could fail or be late).
- The server's block prediction, road prefetch and "Download along the GPS route" use the denser copy, so they follow
  the real road on bends.

## Map
- In-game map (`EarthMap.vue`, `maproute.js`): draws the full-detail route line for the part in view, simplified to
  the zoom (`route_detail` message), sharp at any distance.

## Pre-cache route
- `server/areas.py`: no size limit for a route's corridor or its world build (boxes keep theirs); each imagery square
  and terrain tile takes the zoom of its own latitude; a saved route keeps its trip (start, stops, destination).
- The in-game list of pre-cached areas has **Start** (teleport to the route's start) and **Drive** (set the GPS to it).

## Trip planner
- `server/tripplanner.py`, `server/tripplanner_page.py`: `--trip-planner PORT` serves a world map in the browser
  (127.0.0.1 only, per-run token): pick a route, see its size and days, download it in fast mode without the game.
  Run as `BeamNG.Earth.exe --no-game -- --trip-planner 47620`.

## Tests
New or changed: `server/tests/test_routing.py`, `test_route_retry.py`, `test_areas.py`, `test_tripplanner.py`,
`test_protocol_agreement.py`, `mod/tests/test_gps.lua`, `mod/tests/test_maproute.mjs`.
