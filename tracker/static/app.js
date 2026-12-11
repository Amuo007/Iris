/* Iris Job Tracker: the page. Talks only to the local server (/api/*). */
'use strict'

const $ = (s) => document.querySelector(s)
const state = { q: '', status: '', site: '', days: '', sel: null, jobs: [], terms: [], timer: null, ctl: null, statusTimer: null, gmail: '' }
const STATUS = {
  applied: 'Applied', needs_you: 'Needs you', skipped: 'Skipped', failed: 'Failed', seen: 'Page read'
}

function esc (s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]))
}
function safeUrl (u) {
  return /^https?:\/\//i.test(u || '') ? u : ''
}
function mark (text, terms) {
  let out = esc(text)
  const list = (terms || []).filter((t) => t && t.length >= 2).map((t) => esc(t)).sort((a, b) => b.length - a.length)
  if (!list.length) return out
  const rx = new RegExp('(' + list.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|') + ')', 'gi')
  // only outside of tags (the text is escaped, so there are none) — split keeps entities whole
  return out.split(/(&[a-z#0-9]+;)/i).map((part) => part.startsWith('&') ? part : part.replace(rx, '<mark>$1</mark>')).join('')
}
function when (ms, approx, long) {
  if (!ms) return ''
  const d = new Date(ms)
  const now = new Date()
  const opts = { month: 'short', day: 'numeric' }
  if (d.getFullYear() !== now.getFullYear()) opts.year = 'numeric'
  let s = d.toLocaleDateString(undefined, opts)
  if (!approx) s += ' ' + d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })
  return (approx ? 'about ' : '') + s
}
function badge (j) {
  if (j.kind === 'history') return '<span class="badge history" title="Iris applied or logged this in a step, but it is missing from its applications log">Not in log</span>' +
    (j.status && j.status !== 'applied' ? ' <span class="badge ' + esc(j.status) + '">' + esc(STATUS[j.status] || j.status) + '</span>' : ' <span class="badge applied">Applied</span>')
  if (j.kind === 'posting') return '<span class="badge seen">Page read</span>'
  return '<span class="badge ' + esc(j.status) + '">' + esc(STATUS[j.status] || j.status || '?') + '</span>'
}
function nameHtml (j, terms) {
  const co = j.company ? '<span class="co">' + mark(j.company, terms) + '</span>' : ''
  const ti = j.title ? '<span class="ti">' + mark(j.title, terms) + '</span>' : ''
  return co && ti ? co + ' <span class="muted">·</span> ' + ti : (co || ti || esc(j.url))
}
function toast (msg) {
  const t = document.createElement('div')
  t.className = 'toast'
  t.textContent = msg
  document.body.appendChild(t)
  setTimeout(() => t.remove(), 1800)
}
async function api (path, opts) {
  const r = await fetch(path, opts)
  const body = await r.json().catch(() => ({}))
  if (!r.ok) throw Object.assign(new Error(body.error || r.statusText), { body, code: r.status })
  return body
}

/* ---------- address bar */
function readUrl () {
  const p = new URLSearchParams(location.search)
  state.q = p.get('q') || ''
  state.status = p.get('status') || ''
  state.site = p.get('site') || ''
  state.days = p.get('days') || ''
  const h = new URLSearchParams(location.hash.slice(1))
  state.sel = h.get('job') || null
}
function writeUrl (push) {
  const p = new URLSearchParams()
  if (state.q) p.set('q', state.q)
  if (state.status) p.set('status', state.status)
  if (state.site) p.set('site', state.site)
  if (state.days) p.set('days', state.days)
  const url = location.pathname + (p.toString() ? '?' + p : '') + (state.sel ? '#job=' + encodeURIComponent(state.sel) : '')
  history[push ? 'pushState' : 'replaceState'](null, '', url)
}

/* ---------- status line */
async function loadStatus () {
  try {
    const s = await api('/api/status')
    state.gmail = s.gmail_user || ''
    const c = (s.counts || {})
    const by = s.by_status || {}
    const parts = []
    if (c.logged != null) parts.push((c.logged || 0).toLocaleString() + ' logged')
    if (by.applied != null) parts.push((by.applied || 0).toLocaleString() + ' applied')
    const hist = (s.by_kind || {}).history
    if (hist) parts.push(hist + ' found only in Iris\'s history')
    if (c.descriptions) parts.push(c.descriptions.toLocaleString() + ' with descriptions')
    if (c.emails) parts.push(c.emails.toLocaleString() + ' emails')
    if (s.built_at) parts.push('updated ' + when(s.built_at))
    if (s.building) parts.push(s.built_at ? 'reading new data…' : 'building the index for the first time…')
    if (s.error) parts.push('last update failed')
    $('#stats').textContent = parts.join(' · ') || 'No index yet'
    const sel = $('#site')
    if (s.sites && sel.options.length <= 1) {
      for (const site of s.sites) sel.add(new Option(site, site))
      sel.value = state.site
    }
    clearTimeout(state.statusTimer)
    if (s.building) {
      state.statusTimer = setTimeout(async () => {
        const before = s.built_at
        const n = await loadStatusQuiet()
        if (n && n.built_at !== before) search(true)
      }, 4000)
    }
    return s
  } catch (e) {
    $('#stats').textContent = 'The tracker server is not answering.'
  }
}
async function loadStatusQuiet () {
  const s = await loadStatus()
  return s
}

/* ---------- search */
function search (keepSel) {
  clearTimeout(state.timer)
  state.timer = setTimeout(() => run(keepSel), 160)
}
async function run (keepSel) {
  if (state.ctl) state.ctl.abort()
  state.ctl = new AbortController()
  const p = new URLSearchParams({ q: state.q })
  if (state.status) p.set('status', state.status)
  if (state.site) p.set('site', state.site)
  if (state.days) p.set('days', state.days)
  let r
  try {
    r = await api('/api/search?' + p, { signal: state.ctl.signal })
  } catch (e) {
    if (e.name === 'AbortError') return
    $('#summary').innerHTML = '<span class="warn">' + esc(e.message) + '</span>'
    $('#jobs').innerHTML = ''
    if (e.body && e.body.building) setTimeout(() => run(keepSel), 5000)
    return
  }
  state.jobs = r.jobs || []
  state.terms = (r.terms || []).concat(...Object.values(r.corrected || {}))
  renderSummary(r)
  renderJobs()
  renderHistory(r.history || [])
  renderEmails(r.emails || [])
  writeUrl(false)
  if (r.building) loadStatus()
  if (state.sel && keepSel !== false) openJob(state.sel, false)
}
function renderSummary (r) {
  const bits = []
  const n = r.total || 0
  if (!r.query) bits.push('Newest ' + (r.jobs || []).length + ' jobs')
  else bits.push('<b>' + n.toLocaleString() + '</b> job' + (n === 1 ? '' : 's') + ' for “' + esc(r.query) + '”')
  if (n > (r.jobs || []).length) bits.push('showing the best ' + r.jobs.length)
  for (const [from, to] of Object.entries(r.corrected || {})) {
    bits.push('<span class="fix">no job has “' + esc(from) + '”, so “' + esc(to.join('”, “')) + '” too</span>')
  }
  if (r.partial) bits.push('<span class="warn">no job has every word: these have some of them</span>')
  if (r.optional && r.optional.length) bits.push('<span class="muted">“' + esc(r.optional.join(' ')) + '” not required</span>')
  if (r.ms != null) bits.push('<span class="muted">' + (r.ms / 1000).toFixed(2) + ' s</span>')
  if (r.query) {
    // the mailbox is the one record Iris cannot miss: the confirmations the sites sent
    const gmail = 'https://mail.google.com/mail/' + (state.gmail ? '?authuser=' + encodeURIComponent(state.gmail) : 'u/0/') + '#search/' + encodeURIComponent(r.query)
    bits.push('<a href="' + esc(gmail) + '" target="_blank" rel="noopener noreferrer">Search Gmail too ↗</a>')
  }
  $('#summary').innerHTML = bits.join(' · ')
}
function renderJobs () {
  const ol = $('#jobs')
  if (!state.jobs.length) {
    ol.innerHTML = state.q
      ? '<li class="empty"><b>Nothing found.</b><br>Try fewer words, part of a name (“found” finds Foundry), or “All” and “Any time”.<br>Iris\'s history below is searched too.</li>'
      : '<li class="empty">No jobs yet.</li>'
    return
  }
  ol.innerHTML = state.jobs.map((j, i) => {
    const tags = []
    if (j.site) tags.push('<span>' + esc(j.site) + '</span>')
    if (j.has_description) tags.push('<span class="tag">description</span>')
    if (j.has_resume) tags.push('<span class="tag">resume</span>')
    if (j.emails) tags.push('<span class="tag">' + j.emails + ' email' + (j.emails > 1 ? 's' : '') + '</span>')
    const snip = j.snippet ? '<div class="snip">' + mark(j.snippet, state.terms) + '</div>' : ''
    return '<li class="job' + (j.id === state.sel ? ' sel' : '') + '" data-i="' + i + '" tabindex="0">' +
      '<div class="row1"><div class="name">' + nameHtml(j, state.terms) + '</div><div class="when">' + esc(when(j.updated || j.at, j.approx_time)) + '</div></div>' +
      '<div class="row2">' + badge(j) + tags.join(' · ') + '</div>' + snip + '</li>'
  }).join('')
}
function renderHistory (groups) {
  const sec = $('#history')
  sec.hidden = !groups.length || !state.q
  if (sec.hidden) return
  $('#history-count').textContent = groups.length >= 40 ? '(newest 40 places)' : '(' + groups.length + ')'
  $('#history-list').innerHTML = groups.map((g) => {
    const url = safeUrl(g.url)
    const job = g.job ? '<div>→ <a href="#" data-job="' + esc(g.job_id) + '">' + nameHtml(g.job, state.terms) + '</a> ' + badge(g.job) + '</div>' : ''
    const samples = g.samples.map((s) => '<div class="t"><b>step ' + esc(s.step) + (s.kind !== 'step' ? ' ' + esc(s.kind) : '') + '</b> ' + mark(s.text, state.terms) + '</div>').join('')
    return '<li class="hist"><div class="head"><span>' + esc(when(g.last_at, true)) + ' · session ' + esc(g.session_id) +
      ' · step' + (g.first_step !== g.last_step ? 's ' + esc(g.first_step) + '–' + esc(g.last_step) : ' ' + esc(g.first_step)) +
      '</span><span>' + g.count + ' mention' + (g.count > 1 ? 's' : '') + '</span></div>' +
      (url ? '<a class="url" href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">' + mark(g.title || url, state.terms) + '</a>' : '') +
      job + samples + '</li>'
  }).join('')
}
function renderEmails (emails) {
  const sec = $('#emails')
  sec.hidden = !emails.length
  if (sec.hidden) return
  $('#email-list').innerHTML = emails.map((e) => {
    const url = safeUrl(e.link)
    const subj = mark(e.subject, state.terms)
    return '<li class="hist"><div class="head"><span>' + esc(when(e.at)) + ' · ' + esc(e.sender) + '</span></div>' +
      '<div>' + (url ? '<a href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">' + subj + '</a>' : subj) + '</div>' +
      '<div class="t">' + mark(e.snippet, state.terms) + '</div></li>'
  }).join('')
}

/* ---------- one job */
async function openJob (id, push) {
  state.sel = id
  document.querySelectorAll('.job').forEach((el) => el.classList.toggle('sel', state.jobs[el.dataset.i] && state.jobs[el.dataset.i].id === id))
  writeUrl(push)
  let d
  try {
    d = await api('/api/job?id=' + encodeURIComponent(id))
  } catch (e) {
    return closeJob()
  }
  if (state.sel !== id) return
  $('main').classList.add('with-detail')
  $('#detail').hidden = false
  $('#detail-body').innerHTML = detailHtml(d)
  $('#detail').scrollTop = 0
}
function closeJob () {
  state.sel = null
  $('#detail').hidden = true
  $('main').classList.remove('with-detail')
  document.querySelectorAll('.job.sel').forEach((el) => el.classList.remove('sel'))
  writeUrl(false)
}
function detailHtml (d) {
  const t = state.terms
  const url = safeUrl(d.url)
  const facts = []
  const fact = (k, v) => { if (v) facts.push('<dt>' + esc(k) + '</dt><dd>' + v + '</dd>') }
  fact(d.kind === 'posting' ? 'Read' : (d.kind === 'history' ? 'About' : 'Logged'), esc(when(d.at, d.approx_time, true)))
  if (d.updated && d.updated !== d.at) fact('Last update', esc(when(d.updated, d.approx_time, true)))
  fact('Site', esc(d.site))
  fact('Session', d.session_id ? esc(d.session_id) : '')
  fact('Requisition', esc((d.reqs || []).join(', ')))
  const links = [...new Set([d.url].concat(d.urls || [], d.also_at || []))].map(safeUrl).filter(Boolean)
  if (links.length > 1) fact('Links', links.map((u) => '<a href="' + esc(u) + '" target="_blank" rel="noopener noreferrer">' + esc(u.length > 90 ? u.slice(0, 90) + '…' : u) + '</a>').join('<br>'))
  if (d.resume) fact('Resume', esc(d.resume.split(/[\\/]/).slice(-2).join('/')))
  if (d.description_source) fact('Description', esc(d.description_source) + (d.description_count > 1 ? ' (' + d.description_count + ' copies)' : ''))

  const notes = (d.notes || []).length
    ? '<div class="block"><h3>Notes</h3><ol class="notes">' + d.notes.map((n) => '<li>' + mark(n, t) + '</li>').join('') + '</ol></div>'
    : ''
  const desc = d.description
    ? '<div class="block"><h3>Job description</h3><pre class="desc' + (d.description.length > 1800 ? ' clip' : '') + '">' + mark(d.description, t) + '</pre>' +
      (d.description.length > 1800 ? '<button class="link" data-act="more-desc">Show the whole description</button>' : '') +
      (safeUrl(d.description_url) && d.description_url !== d.url ? '<div class="small muted">From <a href="' + esc(d.description_url) + '" target="_blank" rel="noopener noreferrer">' + esc(d.description_url.slice(0, 80)) + '</a></div>' : '') +
      '</div>'
    : '<div class="block"><h3>Job description</h3><p class="muted small">Iris did not save this posting\'s text.' + (url ? ' The link above opens it, if it is still up.' : '') + '</p></div>'
  const hist = d.history || []
  const histHtml = hist.length
    ? '<div class="block"><h3>Iris\'s steps on this job (' + hist.length + ')</h3><ol class="steps">' +
      hist.map((s, i) => '<li class="' + (s.action ? 'logged' : '') + (i >= 30 ? ' more-steps" hidden="' : '') + '"><span class="n">' + esc(s.session_id.slice(0, 8)) + ' · ' + esc(s.step) + '</span> ' +
        mark(s.action || s.text || s.title, t) + '</li>').join('') + '</ol>' +
      (hist.length > 30 ? '<button class="link" data-act="more-steps">Show all ' + hist.length + ' steps</button>' : '') + '</div>'
    : ''
  const emails = (d.emails || []).length
    ? '<div class="block"><h3>Emails</h3><ol class="others">' + d.emails.map((e) => '<li><span class="muted">' + esc(when(e.at)) + '</span> ' + esc(e.subject) + '</li>').join('') + '</ol></div>'
    : ''
  const others = (d.same_company || []).length
    ? '<div class="block"><h3>Other jobs at ' + esc(d.company) + ' (' + d.same_company.length + ')</h3><ol class="others">' +
      d.same_company.map((o) => '<li data-job="' + esc(o.id) + '">' + badge(o) + ' <span class="t">' + esc(o.title) + '</span> <span class="muted small">' + esc(when(o.updated || o.at)) + '</span></li>').join('') + '</ol></div>'
    : ''
  return '<div class="d-head"><button class="close" data-act="close" aria-label="Close">×</button>' +
    '<h2>' + mark(d.title || d.company || d.url, t) + '</h2>' +
    (d.company && d.title ? '<div class="co">' + mark(d.company, t) + '</div>' : '') +
    '<div>' + badge(d) + '</div></div>' +
    '<div class="actions">' +
    (url ? '<a class="btn primary" href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">Open job link ↗</a><button class="btn" data-act="copy" data-url="' + esc(url) + '">Copy link</button>' : '') +
    (d.resume ? '<button class="btn" data-act="reveal" data-id="' + esc(d.id) + '">Show resume</button>' : '') +
    '</div>' +
    '<dl class="facts">' + facts.join('') + '</dl>' + notes + desc + histHtml + emails + others
}

/* ---------- events */
$('#q').addEventListener('input', (e) => { state.q = e.target.value.trim(); search() })
$('#q').addEventListener('keydown', (e) => {
  if (e.key === 'ArrowDown') { e.preventDefault(); move(1) }
  if (e.key === 'Enter' && state.jobs.length && !state.sel) openJob(state.jobs[0].id, true)
})
$('#status').addEventListener('click', (e) => {
  const b = e.target.closest('button')
  if (!b) return
  state.status = b.dataset.v
  document.querySelectorAll('#status button').forEach((x) => x.classList.toggle('on', x === b))
  search()
})
$('#site').addEventListener('change', (e) => { state.site = e.target.value; search() })
$('#days').addEventListener('change', (e) => { state.days = e.target.value; search() })
$('#refresh').addEventListener('click', async () => {
  try {
    await api('/api/refresh', { method: 'POST', headers: { 'X-Tracker': '1' } })
    toast('Reading Iris\'s files again…')
  } catch (e) { toast(e.message) }
  loadStatus()
})
$('#jobs').addEventListener('click', (e) => {
  const li = e.target.closest('.job')
  if (li) openJob(state.jobs[li.dataset.i].id, true)
})
$('#jobs').addEventListener('keydown', (e) => {
  const li = e.target.closest('.job')
  if (li && e.key === 'Enter') openJob(state.jobs[li.dataset.i].id, true)
})
$('#history-list').addEventListener('click', (e) => {
  const a = e.target.closest('[data-job]')
  if (a) { e.preventDefault(); openJob(a.dataset.job, true) }
})
$('#detail').addEventListener('click', async (e) => {
  const el = e.target.closest('[data-act], [data-job]')
  if (!el) return
  if (el.dataset.job) return openJob(el.dataset.job, true)
  const act = el.dataset.act
  if (act === 'close') closeJob()
  if (act === 'more-desc') { el.previousElementSibling.classList.remove('clip'); el.remove() }
  if (act === 'more-steps') { document.querySelectorAll('.more-steps').forEach((x) => { x.hidden = false }); el.remove() }
  if (act === 'copy') {
    try { await navigator.clipboard.writeText(el.dataset.url); toast('Link copied') } catch (err) { toast('Could not copy') }
  }
  if (act === 'reveal') {
    try { await api('/api/reveal?id=' + encodeURIComponent(el.dataset.id), { method: 'POST', headers: { 'X-Tracker': '1' } }); toast('Shown in Finder') } catch (err) { toast(err.message) }
  }
})
function move (dir) {
  if (!state.jobs.length) return
  let i = state.jobs.findIndex((j) => j.id === state.sel)
  i = Math.max(0, Math.min(state.jobs.length - 1, i + dir))
  openJob(state.jobs[i].id, false)
  const el = document.querySelector('.job[data-i="' + i + '"]')
  if (el) el.scrollIntoView({ block: 'nearest' })
}
document.addEventListener('keydown', (e) => {
  const typing = e.target.matches('input, select, textarea')
  if (e.key === '/' && !typing) { e.preventDefault(); $('#q').focus(); $('#q').select() }
  if (e.key === 'Escape') { if (state.sel) closeJob(); else if (typing) e.target.blur() }
  if (!typing && (e.key === 'ArrowDown' || e.key === 'j')) { e.preventDefault(); move(1) }
  if (!typing && (e.key === 'ArrowUp' || e.key === 'k')) { e.preventDefault(); move(-1) }
})
window.addEventListener('popstate', () => {
  readUrl()
  $('#q').value = state.q
  if (state.sel) openJob(state.sel, false); else closeJob()
  search(false)
})

/* ---------- start */
readUrl()
$('#q').value = state.q
document.querySelectorAll('#status button').forEach((x) => x.classList.toggle('on', x.dataset.v === state.status))
$('#days').value = state.days
loadStatus()
run()
$('#q').focus()
