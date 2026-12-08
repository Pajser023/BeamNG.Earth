// maproute.js: the map's line of a long GPS route at the view's level of detail (server route_detail, 2026-12-05:
// "on longer routes the route on map gets more jagged ... a crisp road no matter the distance").
import assert from 'node:assert/strict'
import * as mr from '../beamng_earth/ui/ui-vue/mods/beamngEarth/maproute.js'

// metres per pixel: ~156 km at zoom 0 on the equator, halved per zoom, shorter by cos(lat)
assert.ok(Math.abs(mr.metresPerPixel(0, 0) - 156543) < 1)
assert.ok(Math.abs(mr.metresPerPixel(60, 10) - 156543 / 1024 / 2) < 0.1)

// the box asked for: the view with half of it around; none across the antimeridian or for the whole world
assert.deepEqual(mr.requestBox([10, 40, 12, 42]), { s: 39, w: 9, n: 43, e: 13 })
assert.equal(mr.requestBox([170, 0, -170, 10]), null)
assert.equal(mr.requestBox([-180, -80, 180, 80]), null)
assert.deepEqual(mr.requestBox([-179.5, -84.9, -178.5, -84]), { s: -85, w: -180, n: -83.55, e: -178 })

// covers: the same route, the view inside the box fetched, a zoom close to the one fetched
const d = { route: 7, box: { s: 39, w: 9, n: 43, e: 13 }, mpp: 10 }
assert.ok(mr.covers(d, 7, [10, 40, 12, 42], 10))
assert.ok(!mr.covers(d, 8, [10, 40, 12, 42], 10), 'another route')
assert.ok(!mr.covers(d, 7, [8, 40, 12, 42], 10), 'panned past it')
assert.ok(!mr.covers(d, 7, [10, 40, 12, 42], 5), 'zoomed in: finer asked for')
assert.ok(!mr.covers(d, 7, [10, 40, 12, 42], 20), 'zoomed out: coarser asked for')
assert.ok(!mr.covers(null, 7, [10, 40, 12, 42], 10))

// the car along: its place on the line when near it, else the share driven
const pieces = [[[45, 19, 0], [45, 19.01, 787], [45, 19.02, 1574]], [[45.5, 19.5, 50000], [45.5, 19.51, 50787]]]
assert.ok(Math.abs(mr.carAlong(pieces, 45.0001, 19.005, 100000, 99000, 100000) - 393.5) < 5, 'on the line')
assert.equal(mr.carAlong(pieces, 46, 20, 100000, 25000, 100000), 75000, 'off the view: the share driven')
assert.equal(mr.carAlong(pieces, null, null, 0, null, 0), 0)

// the paths split at the car: done behind, ahead after, both through the split point
const xy = (lat, lon) => ({ x: (lon - 19) * 1000, y: (45.6 - lat) * 1000 })
const p = mr.paths(pieces, 393.5, xy)
assert.equal(p.done, 'M0.0,600.0L5.0,600.0')
assert.equal(p.ahead, 'M5.0,600.0L10.0,600.0L20.0,600.0 M500.0,100.0L510.0,100.0')
const all = mr.paths(pieces, 1e9, xy)
assert.equal(all.ahead, '', 'all driven')
assert.ok(all.done.startsWith('M0.0,600.0') && all.done.includes(' M500.0,100.0'))
console.log('test_maproute: ok')
