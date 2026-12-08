"""The trip planner's page (tripplanner.py serves it): PAGE (its {{TOKEN}} filled in per run) and APP_JS. A world map
(Leaflet 1.9.4 from unpkg, pinned by its integrity hash (SRI): a changed file is refused; OpenStreetMap's tiles): clicks make the start, the stops and the destination; the route is planned
as soon as there are two, drawn, and estimated for the width picked; Download saves it as a pre-cached route and the
list below follows its progress (the server's 'areas' state, polled)."""

PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="trip-token" content="{{TOKEN}}">
<title>BeamNG.Earth trip planner</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"
      integrity="sha256-p4NxAoJBhIIN+hmNHrzRCf9tD/miZyoHS5obTRR9BMY=" crossorigin="">
<style>
  :root { --bg: #15181d; --panel: #1d2128; --line: #2c323c; --text: #e6e8eb; --dim: #9aa3ad; --accent: #ff8a1f;
          --ok: #3fb950; --warn: #e3b341; --bad: #f85149; --route: #2f81f7; }
  * { box-sizing: border-box; }
  html, body { height: 100%; margin: 0; background: var(--bg); color: var(--text);
               font: 14px/1.4 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
  #app { display: flex; height: 100%; }
  #side { width: 380px; min-width: 320px; overflow-y: auto; background: var(--panel); border-right: 1px solid var(--line);
          padding: 14px 16px 24px; }
  #map { flex: 1; }
  h1 { font-size: 18px; margin: 0 0 2px; }
  h1 span { color: var(--accent); }
  h2 { font-size: 13px; text-transform: uppercase; letter-spacing: .06em; color: var(--dim); margin: 20px 0 8px; }
  .hint { color: var(--dim); font-size: 12.5px; }
  .row { display: flex; gap: 6px; align-items: center; margin: 6px 0; }
  input[type=text] { flex: 1; background: #0f1216; color: var(--text); border: 1px solid var(--line); border-radius: 6px;
                     padding: 7px 9px; font: inherit; }
  button { background: #2a3039; color: var(--text); border: 1px solid #3a414c; border-radius: 6px; padding: 6px 10px;
           font: inherit; cursor: pointer; }
  button:hover:not(:disabled) { background: #333b46; }
  button:disabled { opacity: .45; cursor: default; }
  button.primary { background: var(--accent); border-color: var(--accent); color: #1a1205; font-weight: 600; }
  button.primary:hover:not(:disabled) { background: #ff9d45; }
  button.on { border-color: var(--accent); color: var(--accent); }
  button.small { padding: 3px 7px; font-size: 12.5px; }
  button.danger { border-color: var(--bad); color: var(--bad); }
  .pts { list-style: none; padding: 0; margin: 6px 0; }
  .pts li { display: flex; align-items: center; gap: 6px; padding: 5px 6px; border: 1px solid var(--line);
            border-radius: 6px; margin-bottom: 4px; background: #181c22; }
  .pts .tag { min-width: 22px; height: 22px; border-radius: 11px; display: inline-flex; align-items: center;
              justify-content: center; font-size: 12px; font-weight: 700; background: #39414d; }
  .pts .tag.s { background: var(--ok); color: #06210c; } .pts .tag.d { background: var(--bad); color: #2a0806; }
  .pts .nm { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .card { border: 1px solid var(--line); border-radius: 8px; padding: 10px; background: #181c22; margin: 8px 0; }
  .big { font-size: 16px; font-weight: 600; }
  .err { color: var(--bad); } .warn { color: var(--warn); } .good { color: var(--ok); }
  .bar { height: 6px; background: #2a3039; border-radius: 3px; overflow: hidden; margin-top: 6px; }
  .bar > span { display: block; height: 100%; background: var(--accent); }
  .bar > span.done { background: var(--ok); } .bar > span.paused { background: #6e7681; }
  .area { border: 1px solid var(--line); border-radius: 8px; padding: 8px 10px; margin: 6px 0; background: #181c22; }
  .area .top { display: flex; gap: 6px; align-items: center; }
  .area .nm { flex: 1; font-weight: 600; cursor: pointer; }
  .results { margin: 4px 0; } .results div { padding: 5px 7px; border-radius: 5px; cursor: pointer; }
  .results div:hover { background: #262c35; } .results small { color: var(--dim); }
  .pin { width: 26px; height: 26px; border-radius: 13px; border: 2px solid #fff; display: flex; align-items: center;
         justify-content: center; font: 700 12px system-ui, sans-serif; color: #fff; box-shadow: 0 1px 4px #0009; }
  .pin.s { background: #2ea043; } .pin.v { background: #6e40c9; } .pin.d { background: #da3633; }
  .foot { margin-top: 22px; }
  label.chk { display: flex; gap: 8px; align-items: flex-start; margin: 8px 0; cursor: pointer; }
</style>
</head>
<body>
<div id="app">
  <div id="side">
    <h1>BeamNG.Earth <span>trip planner</span></h1>
    <div class="hint" id="storage">Connecting to the world server...</div>

    <h2>Route</h2>
    <div class="hint">Click the map: the first point is the start, the last is the destination, the ones between are
      stops. Drag a point to move it, right-click it to remove it.</div>
    <div class="row"><input type="text" id="q" placeholder="Search a place, press Enter (or type lat, lon)"></div>
    <div class="results" id="results"></div>
    <ul class="pts" id="pts"></ul>
    <div class="row"><button id="clear">Clear</button><button id="reverse">Reverse</button><button id="fit">Show all</button></div>
    <div id="routeInfo"></div>

    <h2>Download</h2>
    <div class="hint">Width each side of the road:</div>
    <div class="row" id="halves"></div>
    <label class="chk"><input type="checkbox" id="world"><span>Build the world too<br><span class="hint">Roads and
      buildings ready when you arrive. Much bigger and slower (the gas-station data's daily limit), and built again
      after a BeamNG.Earth update.</span></span></label>
    <div id="estimate"></div>
    <div class="row"><input type="text" id="name" maxlength="60" placeholder="Name (optional)"></div>
    <div class="row"><button class="primary" id="download" disabled>Download</button></div>
    <div id="dlMsg" class="hint"></div>

    <h2>Downloads</h2>
    <label class="chk"><input type="checkbox" id="autofast" checked><span>Keep it at full speed<br><span class="hint">Fast
      mode on every CPU core; after a server's daily limit it carries on at full speed the next day by itself.</span></span></label>
    <div id="areas"><div class="hint">Nothing downloaded yet.</div></div>

    <div class="foot hint">Keep the black BeamNG.Earth window open while it downloads; close it to stop (it carries on
      next time). Don't start the game while this runs. In the game: open the map, Places, Pre-cached areas:
      <b>Start</b> takes you to the route's start, <b>Drive</b> sets the GPS to it.</div>
  </div>
  <div id="map"></div>
</div>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"
        integrity="sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo=" crossorigin=""></script>
<script src="/app.js"></script>
</body>
</html>
"""

APP_JS = r"""'use strict'
const TOKEN = document.querySelector('meta[name="trip-token"]').content
const $ = id => document.getElementById(id)
let maxPoints = 12
let halves = [402, 805, 1609, 3219]
let half = 805
let points = []             // [{lat, lon, name}]
let markers = []
let route = null            // {id, points, km, dur}
let routeLine = null
let routeSeq = 0
let est = null
let estSeq = 0
let planTimer = null
let areaLines = {}
let confirmDel = null

const map = L.map('map', { worldCopyJump: true }).setView([45.25, 19.85], 5)
L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
  maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
}).addTo(map)

async function api(name, body) {
  const opt = { method: body === undefined ? 'GET' : 'POST', headers: { 'X-Trip-Token': TOKEN } }
  if (body !== undefined) { opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body) }
  const r = await fetch('/api/' + name, opt)
  let j = null
  try { j = await r.json() } catch (e) { j = null }
  if (!r.ok) throw new Error((j && j.error) || ('HTTP ' + r.status))
  return j
}

function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]) }
function fmtBytes(b) {
  if (!(b >= 0)) return '?'
  if (b >= 1e12) return (b / 1e12).toFixed(2) + ' TB'
  if (b >= 1e9) return (b / 1e9).toFixed(b >= 1e11 ? 0 : 1) + ' GB'
  if (b >= 1e6) return (b / 1e6).toFixed(0) + ' MB'
  return (b / 1e3).toFixed(0) + ' KB'
}
function fmtKm(km) { return km >= 100 ? Math.round(km).toLocaleString() + ' km' : km.toFixed(1) + ' km' }
function fmtDur(s) {
  if (!(s >= 0)) return '?'
  const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60)
  if (h >= 48) return Math.round(h / 24) + ' days ' + (h % 24) + ' h'
  return h ? h + ' h ' + m + ' min' : m + ' min'
}
function role(i) { return i === 0 ? 's' : i === points.length - 1 ? 'd' : 'v' }
function label(i) { return i === 0 ? 'S' : i === points.length - 1 ? 'D' : String(i) }
function pointName(p, i) {
  if (p.name) return p.name
  return (i === 0 ? 'Start' : i === points.length - 1 ? 'Destination' : 'Stop ' + i) + ' (' + p.lat.toFixed(4) + ', ' + p.lon.toFixed(4) + ')'
}

function redraw() {
  markers.forEach(m => map.removeLayer(m))
  markers = points.map((p, i) => {
    const m = L.marker([p.lat, p.lon], {
      draggable: true, icon: L.divIcon({ className: '', html: '<div class="pin ' + role(i) + '">' + label(i) + '</div>', iconSize: [26, 26], iconAnchor: [13, 13] })
    }).addTo(map)
    m.on('dragend', () => { const ll = m.getLatLng(); points[i] = { lat: ll.lat, lon: wrapLon(ll.lng), name: '' }; changed() })
    m.on('contextmenu', () => { points.splice(i, 1); changed() })
    m.bindTooltip(esc(pointName(p, i)))
    return m
  })
  const ul = $('pts')
  ul.innerHTML = points.map((p, i) => '<li><span class="tag ' + role(i) + '">' + label(i) + '</span><span class="nm" title="' +
    esc(pointName(p, i)) + '">' + esc(pointName(p, i)) + '</span>' +
    '<button class="small" data-up="' + i + '"' + (i === 0 ? ' disabled' : '') + '>&uarr;</button>' +
    '<button class="small" data-down="' + i + '"' + (i === points.length - 1 ? ' disabled' : '') + '>&darr;</button>' +
    '<button class="small" data-del="' + i + '">&times;</button></li>').join('') ||
    '<li class="hint">No points yet: click the map.</li>'
}
function wrapLon(lon) { return ((lon + 180) % 360 + 360) % 360 - 180 }

function addPoint(lat, lon, name) {
  if (points.length >= maxPoints) { $('routeInfo').innerHTML = '<div class="warn">At most ' + maxPoints + ' points (start, ' + (maxPoints - 2) + ' stops, destination).</div>'; return }
  points.push({ lat, lon: wrapLon(lon), name: name || '' })
  changed()
}
function changed() {
  route = null; est = null
  if (routeLine) { map.removeLayer(routeLine); routeLine = null }
  redraw()
  $('estimate').innerHTML = ''
  $('download').disabled = true
  $('dlMsg').textContent = ''
  clearTimeout(planTimer)
  if (points.length >= 2) {
    $('routeInfo').innerHTML = '<div class="hint">Planning the route...</div>'
    planTimer = setTimeout(plan, 500)
  } else {
    $('routeInfo').innerHTML = points.length === 1 ? '<div class="hint">Now click the destination.</div>' : ''
  }
}

async function plan() {
  const seq = ++routeSeq
  let r
  try { r = await api('route', { points }) } catch (e) { r = { ok: false, error: e.message } }
  if (seq !== routeSeq) return
  if (!r.ok) { $('routeInfo').innerHTML = '<div class="card err">No route: ' + esc(r.error) + '</div>'; return }
  route = r
  routeLine = L.polyline(r.points, { color: '#2f81f7', weight: 5, opacity: .9 }).addTo(map)
  $('routeInfo').innerHTML = '<div class="card"><div class="big">' + fmtKm(r.km) + '</div><div class="hint">about ' +
    fmtDur(r.dur) + ' of driving (real-world time)</div></div>'
  if (!$('name').value) $('name').placeholder = 'Name (optional): ' + (points[points.length - 1].name || 'Trip of ' + fmtKm(r.km))
  estimate()
}

async function estimate() {
  if (!route) return
  const seq = ++estSeq
  est = null
  $('download').disabled = true
  $('estimate').innerHTML = '<div class="card hint">Working out what it needs' + (route.km > 1000 ? ' (a long route takes a minute or two)' : '') + '...</div>'
  let r
  try { r = await api('estimate', { id: route.id, half, world: $('world').checked }) } catch (e) { r = { ok: false, error: e.message } }
  if (seq !== estSeq) return
  if (!r.ok) { $('estimate').innerHTML = '<div class="card err">' + esc(r.error) + '</div>'; return }
  est = r
  const hosts = (r.hosts || []).filter(h => h[2] > 1).map(h => '<div class="hint">' + esc(h[0]) + ': about ' + Math.ceil(h[2]) +
    ' days (its daily limit)</div>').join('')
  const excl = (r.excluded && r.excluded.length) ? '<div class="hint warn">Not included (fetched while you drive): ' + esc(r.excluded.join(', ')) + '</div>' : ''
  const world = r.worldTiles ? '<div class="hint">Builds ' + r.worldTiles.toLocaleString() + ' road tiles ahead</div>' : ''
  const days = r.days > 1 ? 'about ' + Math.ceil(r.days) + ' days (servers\' daily limits)' : 'well within a day'
  $('estimate').innerHTML = '<div class="card"><div class="big">' + fmtBytes(r.diskBytes) + ' on disk</div>' +
    '<div class="hint">' + fmtBytes(r.downloadBytes) + ' to download &middot; ' + Math.round(r.km2).toLocaleString() + ' km&sup2; corridor &middot; ' +
    (r.missing || 0).toLocaleString() + ' of ' + (r.items || 0).toLocaleString() + ' pieces still to get</div>' +
    '<div class="hint">Time: ' + days + ', depending on how fast the servers answer</div>' + hosts + excl + world + freeNote(r.diskBytes) + '</div>'
  $('download').disabled = false
}
let freeBytes = null
function freeNote(need) {
  if (freeBytes == null) return ''
  return need > freeBytes ? '<div class="err">Only ' + fmtBytes(freeBytes) + ' free on that drive.</div>' : '<div class="hint good">' + fmtBytes(freeBytes) + ' free on that drive.</div>'
}

async function download() {
  if (!route || !est) return
  $('download').disabled = true
  $('dlMsg').textContent = 'Saving...'
  let r
  try { r = await api('download', { id: route.id, half, world: $('world').checked, name: $('name').value || $('name').placeholder.replace(/^Name \(optional\): /, '') }) } catch (e) { r = { ok: false, error: e.message } }
  if (!r.ok) { $('dlMsg').innerHTML = '<span class="err">' + esc(r.error) + '</span>'; $('download').disabled = false; return }
  $('dlMsg').innerHTML = '<span class="good">Saved: downloading now (see Downloads).</span>'
  refresh()
}

function areaText(a) {
  const pct = a.total ? Math.floor(100 * a.done / a.total) : 0
  const st = { done: 'Done', paused: 'Paused', running: 'Downloading', checking: 'Checking what is there', queued: 'Queued', waiting: 'Waiting' }[a.state] || a.state
  return st + (a.state !== 'done' && a.total ? ' ' + pct + '% (' + a.done.toLocaleString() + ' of ' + a.total.toLocaleString() + ')' : '') + (a.msg ? ': ' + a.msg : '')
}
function renderAreas(s) {
  const list = s.areas || []
  const keep = {}
  list.filter(a => a.route).forEach(a => {
    keep[a.id] = true
    const color = a.state === 'done' ? '#3fb950' : '#ff8a1f'
    if (!areaLines[a.id]) {
      areaLines[a.id] = L.polyline(a.route, { color, weight: 3, opacity: .7, dashArray: '6 6' }).addTo(map)
      // (the list carries a preview of the line: the whole of it asked for once, as sharp as the route's own)
      api('arealine?id=' + encodeURIComponent(a.id)).then(r => { if (r && r.ok && areaLines[a.id]) areaLines[a.id].setLatLngs(r.points) }).catch(() => null)
    } else areaLines[a.id].setStyle({ color })
  })
  Object.keys(areaLines).forEach(id => { if (!keep[id]) { map.removeLayer(areaLines[id]); delete areaLines[id] } })
  if (!list.length) { $('areas').innerHTML = '<div class="hint">Nothing downloaded yet.</div>'; return }
  $('areas').innerHTML = list.map(a => {
    const pct = a.state === 'done' ? 100 : (a.total ? 100 * a.done / a.total : 0)
    const fast = s.fast === a.id ? ' <span class="hint">(fast)</span>' : ''
    const kind = a.route ? (a.mode === 'world' ? 'route, world built' : 'route') : (a.mode === 'world' ? 'area, world built' : 'area')
    return '<div class="area"><div class="top"><span class="nm" data-show="' + esc(a.id) + '">' + esc(a.name) + '</span>' +
      (a.state !== 'done' ? '<button class="small" data-op="' + (a.state === 'paused' ? 'resume' : 'pause') + '" data-id="' + esc(a.id) + '">' + (a.state === 'paused' ? 'Resume' : 'Pause') + '</button>' : '') +
      '<button class="small' + (confirmDel === a.id ? ' danger' : '') + '" data-del-area="' + esc(a.id) + '">' + (confirmDel === a.id ? 'Confirm' : 'Delete') + '</button></div>' +
      '<div class="hint">' + kind + fast + ' &middot; ' + esc(areaText(a)) + '</div><div class="bar"><span class="' + esc(a.state) + '" style="width:' + pct.toFixed(1) + '%"></span></div></div>'
  }).join('')
}

let lastStatus = null
async function refresh() {
  let s
  try { s = await api('status') } catch (e) { $('storage').innerHTML = '<span class="err">The world server does not answer: is its window still open?</span>'; return }
  lastStatus = s
  maxPoints = s.maxPoints || maxPoints
  if (s.halves && s.halves.length) halves = s.halves
  freeBytes = s.freeBytes == null ? null : s.freeBytes
  $('storage').innerHTML = 'Saving to <b>' + esc(s.cacheDir) + '</b>' + (s.freeBytes != null ? ' &middot; ' + fmtBytes(s.freeBytes) + ' free' : '') +
    (s.game ? '<br><span class="warn">The game is connected to this server: downloads stay at background speed.</span>' : '') +
    (s.error ? '<br><span class="err">' + esc(s.error) + '</span>' : '')
  $('autofast').checked = !!s.autoFast
  renderAreas(s)
}

function renderHalves() {
  $('halves').innerHTML = halves.map(h => '<button class="small' + (h === half ? ' on' : '') + '" data-half="' + h + '">' + (h / 1000).toFixed(1) + ' km</button>').join('')
}

async function search() {
  const q = $('q').value.trim()
  const m = q.match(/^\s*(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)\s*$/)
  if (m) { addPoint(parseFloat(m[1]), parseFloat(m[2]), ''); map.panTo([parseFloat(m[1]), parseFloat(m[2])]); $('q').value = ''; return }
  if (q.length < 3) return
  $('results').innerHTML = '<div class="hint">Searching...</div>'
  let r
  try { r = await api('search', { q }) } catch (e) { r = { ok: false, error: e.message, results: [] } }
  if (!r.ok && !(r.results || []).length) { $('results').innerHTML = '<div class="err">' + esc(r.error || 'No answer') + '</div>'; return }
  $('results').innerHTML = (r.results || []).map((x, i) => '<div data-res="' + i + '">' + esc(x.name) + (x.detail ? ' <small>' + esc(x.detail) + '</small>' : '') + '</div>').join('') || '<div class="hint">Nothing found.</div>'
  $('results').onclick = ev => {
    const el = ev.target.closest('[data-res]')
    if (!el) return
    const x = r.results[+el.dataset.res]
    addPoint(x.lat, x.lon, x.name)
    map.setView([x.lat, x.lon], Math.max(map.getZoom(), 9))
    $('results').innerHTML = ''; $('q').value = ''
  }
}

map.on('click', e => addPoint(e.latlng.lat, e.latlng.lng, ''))
$('pts').addEventListener('click', ev => {
  const b = ev.target.closest('button')
  if (!b) return
  if (b.dataset.del !== undefined) points.splice(+b.dataset.del, 1)
  else if (b.dataset.up !== undefined) { const i = +b.dataset.up; [points[i - 1], points[i]] = [points[i], points[i - 1]] }
  else if (b.dataset.down !== undefined) { const i = +b.dataset.down; [points[i + 1], points[i]] = [points[i], points[i + 1]] }
  changed()
})
$('clear').onclick = () => { points = []; changed() }
$('reverse').onclick = () => { points.reverse(); changed() }
$('fit').onclick = () => {
  const ll = points.map(p => [p.lat, p.lon]).concat(routeLine ? routeLine.getLatLngs().map(x => [x.lat, x.lng]) : [])
  if (ll.length) map.fitBounds(ll, { padding: [30, 30] })
}
$('halves').onclick = ev => { const b = ev.target.closest('[data-half]'); if (!b) return; half = +b.dataset.half; renderHalves(); estimate() }
$('world').onchange = () => estimate()
$('download').onclick = download
$('q').addEventListener('keydown', ev => { if (ev.key === 'Enter') search() })
$('autofast').onchange = async () => { try { await api('autofast', { on: $('autofast').checked }) } catch (e) {} refresh() }
$('areas').addEventListener('click', async ev => {
  const show = ev.target.closest('[data-show]')
  if (show && areaLines[show.dataset.show]) { map.fitBounds(areaLines[show.dataset.show].getBounds(), { padding: [30, 30] }); return }
  const b = ev.target.closest('button')
  if (!b) return
  if (b.dataset.op) { await api('cmd', { area: b.dataset.id, op: b.dataset.op }).catch(() => null); refresh(); return }
  if (b.dataset.delArea) {
    if (confirmDel !== b.dataset.delArea) { confirmDel = b.dataset.delArea; setTimeout(() => { confirmDel = null; if (lastStatus) renderAreas(lastStatus) }, 4000); if (lastStatus) renderAreas(lastStatus); return }
    confirmDel = null
    await api('cmd', { area: b.dataset.delArea, op: 'delete' }).catch(() => null)
    refresh()
  }
})

renderHalves()
redraw()
refresh()
setInterval(refresh, 2000)
"""
