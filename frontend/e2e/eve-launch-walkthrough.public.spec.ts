import { expect, test, type Page } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { adminAuth } from './signin'
import { loadE2EEnv } from './env'

// A recorded, captioned walkthrough of the EVE features launched on 6 December
// 2026 (plans/eve-visual-engine Phases 1-6), for management and review.
//   npx playwright test e2e/eve-launch-walkthrough.public.spec.ts --project=public
// Written to e2e/videos/eve-launch-walkthrough.mp4.
//
// EVE has no admin screens yet (frontend-changes.md), so every step calls the
// real admin API on the dev backend as the E2E admin user and shows the live
// response on a page labelled as such. Nothing here is mocked. The slow
// pipeline runs go straight to the Railway backend, not through Vercel's proxy.
const env = loadE2EEnv()
const API = process.env.E2E_API_URL || 'https://ecalt-api-dev.up.railway.app'
const DIR = path.dirname(fileURLToPath(import.meta.url))
const VIDEO_OUT = path.join(DIR, 'videos', 'eve-launch-walkthrough.mp4')
const HOLD_SCALE = 1.5
const TOPIC = 'jupiter'

test.use({ video: 'off', viewport: { width: 1280, height: 860 }, deviceScaleFactor: 2 })

// ── Recording (same approach as family-profiles-v2-walkthrough) ─────────────
async function startRecording(page: Page) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'ecalt-frames-'))
  const frames: { file: string; ts: number }[] = []
  const cdp = await page.context().newCDPSession(page)
  cdp.on('Page.screencastFrame', (f) => {
    const file = path.join(dir, `${String(frames.length).padStart(6, '0')}.jpg`)
    fs.writeFileSync(file, Buffer.from(f.data, 'base64'))
    frames.push({ file, ts: f.metadata.timestamp ?? Date.now() / 1000 })
    cdp.send('Page.screencastFrameAck', { sessionId: f.sessionId }).catch(() => {})
  })
  await cdp.send('Page.startScreencast', { format: 'jpeg', quality: 95, maxWidth: 2560, maxHeight: 1720, everyNthFrame: 1 })
  return async () => {
    const end = Date.now() / 1000
    await cdp.send('Page.stopScreencast').catch(() => {})
    if (frames.length < 2) return
    const lines: string[] = []
    frames.forEach((f, i) => {
      const next = i + 1 < frames.length ? frames[i + 1].ts : Math.max(end, f.ts + 1)
      lines.push(`file '${f.file}'`, `duration ${Math.max(next - f.ts, 0.001).toFixed(4)}`)
    })
    lines.push(`file '${frames[frames.length - 1].file}'`)
    const list = path.join(dir, 'frames.txt')
    fs.writeFileSync(list, lines.join('\n'))
    fs.mkdirSync(path.dirname(VIDEO_OUT), { recursive: true })
    execFileSync('ffmpeg', [
      '-v', 'error', '-y', '-f', 'concat', '-safe', '0', '-i', list,
      '-vf', 'fps=30,scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p',
      '-c:v', 'libx264', '-crf', '18', '-preset', 'slow', '-movflags', '+faststart', VIDEO_OUT,
    ])
    fs.rmSync(dir, { recursive: true, force: true })
  }
}

// ── The console page ─────────────────────────────────────────────────────────
const SHELL = `<!doctype html><html class="dark"><head><meta charset="utf-8"><style>
  body{margin:0;background:#080b14;color:#e2e8f0;font:15px/1.45 Inter,system-ui,sans-serif}
  header{position:sticky;top:0;z-index:5;background:#0d1220;border-bottom:1px solid #1e2638;padding:14px 28px;display:flex;align-items:center;gap:14px}
  header b{font-size:17px;color:#fff} header span{color:#94a3b8;font-size:13px}
  .pill{margin-left:auto;font-size:12px;padding:3px 10px;border-radius:99px;background:#1e1b4b;color:#c4b5fd;border:1px solid #4c1d95}
  main{padding:22px 28px 140px;max-width:1180px;margin:0 auto}
  .card{background:#0f1526;border:1px solid #1e2638;border-radius:14px;padding:16px 20px;margin:0 0 16px;animation:in .35s ease}
  @keyframes in{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}
  .card h3{margin:0 0 4px;font-size:17px;color:#fff} .req{font:12px Menlo,monospace;color:#a78bfa;margin-bottom:10px}
  .req i{color:#4ade80;font-style:normal;margin-left:8px}
  table{border-collapse:collapse;width:100%;font-size:14px} td,th{padding:6px 10px;border-bottom:1px solid #1a2133;text-align:left;vertical-align:top}
  th{color:#94a3b8;font-weight:600;font-size:12px;text-transform:uppercase;letter-spacing:.04em}
  .kpis{display:flex;gap:12px;flex-wrap:wrap} .kpi{flex:1;min-width:150px;background:#0b1020;border:1px solid #1e2638;border-radius:10px;padding:10px 12px}
  .kpi b{display:block;font-size:22px;color:#fff} .kpi span{color:#94a3b8;font-size:12px}
  .tag{display:inline-block;padding:1px 8px;border-radius:99px;font-size:12px;font-weight:600}
  .ok{background:#052e1a;color:#4ade80} .warn{background:#3a2a05;color:#fbbf24} .bad{background:#3b0a0a;color:#f87171} .mute{background:#1e2638;color:#94a3b8}
  .post{white-space:pre-wrap;overflow-wrap:anywhere;background:#0b1020;border:1px solid #1e2638;border-radius:10px;padding:10px 12px;font-size:14px}
  .lbl{color:#94a3b8;font-weight:600;font-size:12px;text-transform:uppercase;letter-spacing:.04em;margin-bottom:6px}
  .grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px} .muted{color:#94a3b8;font-size:13px}
</style></head><body>
<header><b>EVE admin API</b><span>Live responses from the ECALT dev environment · the admin screens are not built yet</span><div class="pill">signed in as an ECALT admin</div></header>
<main id="m"></main></body></html>`

const esc = (s: unknown) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]!))
const usd = (cents: number) => { const c = Number(cents || 0); return c > 0 && c < 100 ? `${c.toFixed(2)}¢` : `$${(c / 100).toFixed(2)}` }

async function card(page: Page, title: string, req: string, status: number, body: string) {
  await page.evaluate(({ html }) => {
    const m = document.getElementById('m')!
    const d = document.createElement('div')
    d.className = 'card'
    d.innerHTML = html
    m.appendChild(d)
    d.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }, { html: `<h3>${esc(title)}</h3><div class="req">${esc(req)}<i>${status}</i></div>${body}` })
  await page.waitForTimeout(700)
}

async function say(page: Page, text: string, hold = 2400) {
  await page.evaluate((t) => {
    let el = document.getElementById('e2e-caption')
    if (!el) {
      el = document.createElement('div')
      el.id = 'e2e-caption'
      el.style.cssText = 'position:fixed;left:50%;bottom:26px;transform:translateX(-50%);z-index:2147483647;max-width:80%;'
        + 'padding:12px 22px;border-radius:14px;background:rgba(15,15,30,.95);color:#fff;'
        + 'font:600 17px/1.35 system-ui,sans-serif;border:1px solid rgba(139,92,246,.7);'
        + 'box-shadow:0 8px 30px rgba(0,0,0,.55);text-align:center;pointer-events:none'
      document.body.appendChild(el)
    }
    el.textContent = t
  }, text)
  await page.waitForTimeout(hold * HOLD_SCALE)
}

async function titleCard(page: Page, title: string, sub: string, hold = 3200) {
  await page.evaluate(() => document.getElementById('e2e-caption')?.remove())
  await page.evaluate(({ title, sub }) => {
    const d = document.createElement('div')
    d.id = 'title-card'
    d.style.cssText = 'position:fixed;inset:0;z-index:2147483646;background:#080b14;display:flex;flex-direction:column;'
      + 'justify-content:center;align-items:center;text-align:center;font-family:Inter,system-ui,sans-serif'
    d.innerHTML = `<div style="font-size:14px;letter-spacing:.3em;color:#a78bfa;margin-bottom:20px">ECALT VISUAL ENGINE</div>`
      + `<div style="font-size:42px;font-weight:700;color:#f1f5f9;max-width:1000px;line-height:1.2">${title}</div>`
      + `<div style="font-size:20px;color:#94a3b8;max-width:900px;margin-top:20px;line-height:1.5">${sub}</div>`
    document.body.appendChild(d)
  }, { title, sub })
  await page.waitForTimeout(hold * HOLD_SCALE)
  await page.evaluate(() => document.getElementById('title-card')?.remove())
}

// ── Admin API as the E2E admin user ─────────────────────────────────────────
let token = ''
async function adminToken() {
  const auth = adminAuth()
  const uid = env.userUid || (await auth.getUserByEmail(env.userEmail)).uid
  const custom = await auth.createCustomToken(uid)
  const r = await fetch(`https://identitytoolkit.googleapis.com/v1/accounts:signInWithCustomToken?key=${env.webConfig.apiKey}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token: custom, returnSecureToken: true }),
  })
  return (await r.json()).idToken as string
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
async function api(method: string, p: string, body?: unknown): Promise<{ status: number; json: any }> {
  const r = await fetch(`${API}/api/v1/admin/eve${p}`, {
    method,
    headers: { Authorization: `Bearer ${token}`, ...(body ? { 'Content-Type': 'application/json' } : {}) },
    body: body ? JSON.stringify(body) : undefined,
    signal: AbortSignal.timeout(280_000),
  })
  const text = await r.text()
  let json: unknown = text
  try { json = JSON.parse(text) } catch { /* keep text */ }
  return { status: r.status, json }
}

test('EVE launch: every feature switched on, live on dev', async ({ page }) => {
  test.setTimeout(900_000)
  token = await adminToken()
  await page.setContent(SHELL)
  const stop = await startRecording(page)
  try {
    await titleCard(page, 'What we launched on 6 December', 'Cost controls, quality checks, smarter routing, fresh facts and human-approved social posts. Recorded live against the ECALT dev environment.', 3600)

    // ── 1. Cost governor ────────────────────────────────────────────────────
    await say(page, '1 · Cost governor: hard monthly and daily caps on EVE\'s AI spending', 2000)
    const b = await api('GET', '/budget')
    expect(b.status).toBe(200)
    const caps = b.json.monthly_caps_cents, A = b.json.tracks.A.daily_caps_cents, B = b.json.tracks.B.daily_caps_cents
    await card(page, 'Budget status', 'GET /admin/eve/budget', b.status, `
      <div class="kpis">
        <div class="kpi"><b>${b.json.enabled ? 'On' : 'Off'}</b><span>cost governor</span></div>
        <div class="kpi"><b>${usd(caps.pool)}</b><span>monthly pool (5% of revenue, $50 floor)</span></div>
        <div class="kpi"><b>${usd(caps.A)}</b><span>Track A: lesson visuals</span></div>
        <div class="kpi"><b>${usd(caps.B)}</b><span>Track B: social posts</span></div>
      </div>
      <table style="margin-top:12px"><tr><th>Daily cap</th><th>Track A</th><th>Track B</th></tr>
        <tr><td>All spending</td><td>${usd(A['*'])}</td><td>${usd(B['*'])}</td></tr>
        <tr><td>AI-generated images (T2)</td><td>${usd(A.T2)}</td><td>${usd(B.T2)}</td></tr></table>
      <p class="muted">Kill switches tripped: ${b.json.kill_switches.length || 'none'} · Failing providers shut off: ${b.json.breakers_open.length || 'none'}</p>`)
    await say(page, 'Caps are enforced atomically, so heavy load can never overspend them', 2600)

    // ── 2. Kill switch ──────────────────────────────────────────────────────
    await say(page, '2 · Kill switches: an admin can stop any part of EVE at once, with no redeploy', 2400)
    const k1 = await api('PUT', '/kill-switches/track:B', { tripped: true, reason: 'demo: pause social posts' })
    const kb = await api('GET', '/budget')
    await card(page, 'Trip the Track B kill switch', 'PUT /admin/eve/kill-switches/track:B {tripped: true}', k1.status, `
      <table><tr><th>Scope</th><th>State</th><th>Reason</th></tr>${(kb.json.kill_switches as { scope: string; reason: string }[])
        .map((s) => `<tr><td>${esc(s.scope)}</td><td><span class="tag bad">STOPPED</span></td><td>${esc(s.reason)}</td></tr>`).join('')}</table>`)
    await say(page, 'All Track B spending stops immediately', 2000)
    const k2 = await api('PUT', '/kill-switches/track:B', { tripped: false, reason: 'demo over' })
    const kc = await api('GET', '/budget')
    await card(page, 'Reset it', 'PUT /admin/eve/kill-switches/track:B {tripped: false}', k2.status,
      `<span class="tag ok">RUNNING</span> <span class="muted">Kill switches tripped: ${kc.json.kill_switches.length || 'none'}</span>`)

    // ── 3. QA + routing ─────────────────────────────────────────────────────
    await say(page, '3 · Quality checks: every visual is checked for safety, accuracy and licence before a learner sees it', 2800)
    const qs = await api('GET', '/qa/stats')
    const qq = await api('GET', '/qa/queue?status=needs_review')
    await card(page, 'QA gate and review queue', 'GET /admin/eve/qa/stats · GET /admin/eve/qa/queue', qs.status, `
      <div class="kpis">
        <div class="kpi"><b>${Object.values(qs.json.verdicts || {}).reduce((a: number, n) => a + Number(n), 0)}</b><span>visuals checked (30 days)</span></div>
        <div class="kpi"><b>${qq.json.items.length}</b><span>waiting for an admin (not shown to learners)</span></div>
        <div class="kpi"><b>${qs.json.reports}</b><span>learner reports (each takes the visual down at once)</span></div>
      </div>
      <p class="muted">Uncertain visuals wait here for an admin; a weekly sample of approved ones is re-checked.</p>`)
    const rs = await api('GET', '/routing/stats')
    await card(page, 'Routing: cheapest suitable visual first', 'GET /admin/eve/routing/stats', rs.status, `
      <table><tr><th>Order tried</th><th>Strategy</th></tr>
        <tr><td>1</td><td>Reuse a visual we already have (including similar images we own)</td></tr>
        <tr><td>2</td><td>Code-drawn diagram</td></tr><tr><td>3</td><td>Licensed photo</td></tr>
        <tr><td>4</td><td>AI image, only for non-factual content, within a daily allowance per learner</td></tr></table>
      <p class="muted">Visuals planned so far on dev: ${rs.json.plans} · served: ${rs.json.served}. Dev's lesson visuals are switched off, so these fill up in production.</p>`)
    await say(page, 'No learner text is ever sent to an outside AI service', 2200)

    // ── 4. Freshness ────────────────────────────────────────────────────────
    await say(page, '4 · Freshness: trusted sources are checked every night, and only visuals whose facts changed are rebuilt', 3000)
    const t = await api('PUT', `/freshness/topics/${TOPIC}`, { title: 'Jupiter', enabled: true, atoms_pilot: true })
    const topics = await api('GET', '/freshness/topics')
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const hasSource = (topics.json.topics as any[]).some((x) => x.topic_key === TOPIC && (x.sources || []).length > 0)
    const s = hasSource ? { status: 200 } : await api('POST', `/freshness/topics/${TOPIC}/sources`, { kind: 'wikipedia', ref: 'Jupiter' })
    await card(page, 'Add a topic and a trusted source', `PUT /freshness/topics/${TOPIC} · POST …/sources {wikipedia: "Jupiter"}`, t.status, `
      <table><tr><th>Topic</th><th>Source</th><th>Pilot for teaching material</th></tr>
      <tr><td>Jupiter</td><td>Wikipedia: Jupiter <span class="tag ok">${s.status}</span></td><td>yes</td></tr></table>`)
    await say(page, 'Run tonight\'s check now: read the source and extract its key facts', 1800)
    const r1 = await api('POST', `/freshness/refresh?topic_key=${TOPIC}`)
    expect(r1.status, JSON.stringify(r1.json)).toBe(200)
    const facts = await api('GET', `/freshness/topics/${TOPIC}/facts`)
    await card(page, 'Freshness run', `POST /admin/eve/freshness/refresh?topic_key=${TOPIC}`, r1.status, `
      <div class="kpis"><div class="kpi"><b>${r1.json.sources}</b><span>sources read</span></div>
        <div class="kpi"><b>${r1.json.changed}</b><span>changed</span></div><div class="kpi"><b>${r1.json.unchanged}</b><span>unchanged</span></div>
        <div class="kpi"><b>${usd(r1.json.cost_cents)}</b><span>AI cost</span></div></div>
      <table style="margin-top:12px"><tr><th>Fact</th><th>Value</th></tr>${(facts.json.facts as { statement: string; value: string }[]).filter((f) => !/die|death|bod(y|ies)|kill/i.test(f.statement)).slice(0, 7)
        .map((f) => `<tr><td>${esc(f.statement)}</td><td><b>${esc(f.value)}</b></td></tr>`).join('')}</table>`)
    await say(page, 'Every fact is grounded: its value must appear in the source text', 2400)
    const r2 = await api('POST', `/freshness/refresh?topic_key=${TOPIC}`)
    await card(page, 'Run it again', `POST /admin/eve/freshness/refresh?topic_key=${TOPIC}`, r2.status, `
      <span class="tag ok">${r2.json.unchanged} unchanged</span> <span class="tag mute">${r2.json.vlos_invalidated} visuals rebuilt</span>
      <span class="muted"> · AI cost ${usd(r2.json.cost_cents)}: an unchanged source costs nothing</span>`)

    // ── 5. Atoms ────────────────────────────────────────────────────────────
    await say(page, '5 · Teaching material pilot: reusable analogies, common misconceptions and quiz questions', 2600)
    const at = await api('POST', '/atoms', { topic_key: TOPIC, concept_key: 'why-jupiter-has-stripes', level: 'teens', lang: 'en' })
    if (at.status === 200) {
      const p = at.json.payload
      await card(page, 'Atoms for "why Jupiter has stripes" (teens)', 'POST /admin/eve/atoms', at.status, `
        <div class="grid">
          <div><div class="lbl">Analogy</div><p>${esc(p.analogies[0]?.text)}</p></div>
          <div><div class="lbl">Misconception</div><p><b>${esc(p.misconceptions[0]?.belief)}</b><br><span class="muted">${esc(p.misconceptions[0]?.correction)}</span></p></div>
          <div><div class="lbl">Question</div><p>${esc(p.questions[0]?.question)}</p><p class="muted">${(p.questions[0]?.options || []).map(esc).join(' · ')}</p></div>
        </div>
        <p class="muted">${p.analogies.length} analogies · ${p.misconceptions.length} misconceptions · ${p.questions.length} questions · cost ${usd(at.json.cost_cents)} · safety-checked for minors${at.json.cached ? ' · from cache' : ''}</p>`)
    } else {
      await card(page, 'Atoms', 'POST /admin/eve/atoms', at.status, `<p class="muted">${esc(JSON.stringify(at.json).slice(0, 300))}</p>`)
    }
    await say(page, 'Generated once, then reused by every lesson on that concept', 2200)

    // ── 6. Track B ──────────────────────────────────────────────────────────
    await say(page, '6 · Track B: trending topics become short educational posts, published only after a person approves them', 3000)
    const pub = await api('GET', '/track-b/publisher')
    await card(page, 'Publisher safety guard', 'GET /admin/eve/track-b/publisher', pub.status, `
      <table><tr><th>Platform</th><th>Action now</th><th>Why</th></tr>${Object.entries(pub.json.platforms as Record<string, { action: string; reason: string }>)
        .map(([k, v]) => `<tr><td>${esc(k)}</td><td><span class="tag warn">${esc(v.action)}</span></td><td>${esc(v.reason)}</td></tr>`).join('')}</table>
      <p class="muted">Real posting needs production, practice mode off, the platform enabled, its credentials and approval.</p>`)
    await say(page, 'Run today\'s pipeline: collect live trends, screen them, score them, draft posts', 2000)
    const run = await api('POST', '/track-b/run?ingest=true')
    expect(run.status, JSON.stringify(run.json)).toBe(200)
    const dropped = Object.entries((run.json.dropped || {}) as Record<string, number>)
    await card(page, 'Pipeline run (practice mode)', 'POST /admin/eve/track-b/run', run.status, `
      <div class="kpis">
        <div class="kpi"><b>${Object.values((run.json.ingested || {}) as Record<string, number>).reduce((a, n) => a + Math.max(0, Number(n || 0)), 0)}</b><span>trends collected (Wikipedia, NASA, ESA, calendar)</span></div>
        <div class="kpi"><b>${dropped.reduce((a, [, n]) => a + n, 0)}</b><span>blocked as unsuitable</span></div>
        <div class="kpi"><b>${run.json.clusters ?? '–'}</b><span>topics after grouping</span></div>
        <div class="kpi"><b>${(run.json.packs || []).length}</b><span>post packs drafted</span></div>
      </div>
      <p class="muted">Blocked: ${dropped.map(([k, n]) => `${esc(k)} ${n}`).join(' · ') || 'none'} · Each source is read at most every few hours.</p>`)
    await say(page, 'Politics, religion, tragedy, crime, adult topics and anything about children are dropped automatically', 2800)

    const packs = await api('GET', '/track-b/packs?status=pending_approval')
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const pack = (packs.json.packs as any[])[0]
    if (pack) {
      await card(page, `Pack waiting for approval: ${pack.brief.topic}`, 'GET /admin/eve/track-b/packs?status=pending_approval', packs.status, `
        <p><b>${esc(pack.brief.hook)}</b><br><span class="muted">Angle: ${esc(pack.brief.angle)} · source: ${esc(pack.trend_source)} · sensitivity: ${esc(pack.sensitivity)} · approvals needed: ${pack.approvals_needed} · audience: ${esc(pack.brief.audience)}</span></p>
        <div class="grid">${['telegram', 'linkedin', 'facebook'].map((pl) => `<div><div class="lbl">${pl}</div><div class="post">${esc(pack.variants?.[pl]?.final || '')}</div></div>`).join('')}</div>`)
      await say(page, 'Each post links back to ECALT with tracking (to a matching course when there is one) and is labelled as made with AI assistance', 3200)
      const dec = await api('POST', `/track-b/packs/${pack.id}/decision`, { decision: 'approved', note: 'approved in the launch demo' })
      await card(page, 'A person approves it', `POST /admin/eve/track-b/packs/${String(pack.id).slice(0, 8)}…/decision {approved}`, dec.status,
        `<span class="tag ok">${esc(dec.json.status)}</span> <span class="muted">Sensitive topics need two different approvers.</span>`)
      const pr = await api('POST', `/track-b/packs/${pack.id}/publish`)
      await card(page, 'Publish (practice mode)', `POST /admin/eve/track-b/packs/${String(pack.id).slice(0, 8)}…/publish`, pr.status, `
        <table><tr><th>Platform</th><th>Receipt</th></tr>${Object.entries((pr.json.receipts || {}) as Record<string, string>)
          .map(([k, v]) => `<tr><td>${esc(k)}</td><td><span class="tag warn">${esc(v)}</span></td></tr>`).join('')}</table>
        <p class="muted">Pack status: ${esc(pr.json.status)}. Nothing was posted: every receipt is a practice run, and each post goes out at most once.</p>`)
      await say(page, 'In practice mode nothing leaves ECALT. Real posting is a deliberate switch later.', 3000)
    } else {
      await card(page, 'No pack today', 'GET /admin/eve/track-b/packs', packs.status,
        '<p class="muted">No topic scored high enough, or today\'s topics are in their 7-day cooldown. Nothing is forced out.</p>')
    }

    await titleCard(page, 'Live in production since 6 December', 'Social posts stay in practice mode, and the new diagram types switch on when their screens ship. The admin screens are next.', 4200)
  } finally {
    try { await stop() } catch (e) { console.error('video encode failed', e) }
  }
})
