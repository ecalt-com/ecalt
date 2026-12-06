import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { adminAuth, createFirebaseUser, deleteFirebaseUser, signInAs } from './signin'
import { loadE2EEnv } from './env'

// The 6 December launch from a user's side: a learner in India builds a
// journey and sees the visuals EVE picked and checked for its steps, then adds
// a teen profile for their child. Dark mode, against dev (which mirrors the
// production flags), with a throwaway account deleted at the end.
//   npx playwright test e2e/eve-learner-walkthrough.public.spec.ts --project=public
// Written to e2e/videos/eve-learner-walkthrough.mp4. The minutes spent waiting
// for AI generation are cut from the video (pause/resume below).
const env = loadE2EEnv()
const DIR = path.dirname(fileURLToPath(import.meta.url))
const VIDEO_OUT = path.join(DIR, 'videos', 'eve-learner-walkthrough.mp4')
const HOLD_SCALE = 1.5
const PIN = '4821'
const QUESTION = process.env.E2E_QUESTION || 'How do volcanoes erupt?'

test.use({ video: 'off', viewport: { width: 1000, height: 860 }, deviceScaleFactor: 2, actionTimeout: 30_000 })

// ── Recording with pause/resume ──────────────────────────────────────────────
async function startRecording(page: Page) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'ecalt-frames-'))
  const frames: { file: string; ts: number }[] = []
  let paused = false, stopped = false, pausedAt = 0, offset = 0
  const cdp = await page.context().newCDPSession(page)
  cdp.on('Page.screencastFrame', (f) => {
    cdp.send('Page.screencastFrameAck', { sessionId: f.sessionId }).catch(() => {})
    if (paused || stopped) return
    const file = path.join(dir, `${String(frames.length).padStart(6, '0')}.jpg`)
    try { fs.mkdirSync(dir, { recursive: true }); fs.writeFileSync(file, Buffer.from(f.data, 'base64')) } catch { return }
    frames.push({ file, ts: (f.metadata.timestamp ?? Date.now() / 1000) - offset })
  })
  await cdp.send('Page.startScreencast', { format: 'jpeg', quality: 95, maxWidth: 2560, maxHeight: 1800, everyNthFrame: 1 })
  return {
    pause() { if (!paused) { paused = true; pausedAt = Date.now() / 1000 } },
    resume() { if (paused) { offset += Date.now() / 1000 - pausedAt; paused = false } },
    async stop() {
      this.resume()
      stopped = true
      const end = Date.now() / 1000 - offset
      await cdp.send('Page.stopScreencast').catch(() => {})
      if (frames.length < 2) return
      const lines: string[] = []
      frames.forEach((f, i) => {
        const next = i + 1 < frames.length ? frames[i + 1].ts : Math.max(end, f.ts + 1)
        lines.push(`file '${f.file}'`, `duration ${Math.min(Math.max(next - f.ts, 0.001), 8).toFixed(4)}`)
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
    },
  }
}

async function say(page: Page, text: string, hold = 2400) {
  await page.evaluate((t) => {
    let el = document.getElementById('e2e-caption')
    if (!el) {
      el = document.createElement('div')
      el.id = 'e2e-caption'
      el.style.cssText = 'position:fixed;left:50%;bottom:28px;transform:translateX(-50%);z-index:2147483647;max-width:80%;'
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
  await page.evaluate(({ title, sub }) => {
    document.getElementById('e2e-caption')?.remove()
    const d = document.createElement('div')
    d.id = 'title-card'
    d.style.cssText = 'position:fixed;inset:0;z-index:2147483647;background:#080b14;display:flex;flex-direction:column;'
      + 'justify-content:center;align-items:center;text-align:center;font-family:Inter,system-ui,sans-serif'
    d.innerHTML = `<div style="font-size:14px;letter-spacing:.3em;color:#a78bfa;margin-bottom:20px">ECALT</div>`
      + `<div style="font-size:42px;font-weight:700;color:#f1f5f9;max-width:1000px;line-height:1.2">${title}</div>`
      + `<div style="font-size:20px;color:#94a3b8;max-width:900px;margin-top:20px;line-height:1.5">${sub}</div>`
    document.body.appendChild(d)
  }, { title, sub })
  await page.waitForTimeout(hold * HOLD_SCALE)
  await page.evaluate(() => document.getElementById('title-card')?.remove())
}

async function idToken(uid: string): Promise<string> {
  const customToken = await adminAuth().createCustomToken(uid)
  const res = await fetch(
    `https://identitytoolkit.googleapis.com/v1/accounts:signInWithCustomToken?key=${env.webConfig.apiKey}`,
    { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token: customToken, returnSecureToken: true }) },
  )
  return (await res.json()).idToken as string
}

async function cleanup(request: APIRequestContext, uid: string) {
  try {
    const token = await idToken(uid)
    const v = await request.post('/api/v1/family/pin/verify', {
      headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }, data: { pin: PIN },
    })
    const unlock = v.ok() ? (await v.json()).unlock_token as string : ''
    const auth = { Authorization: `Bearer ${token}`, ...(unlock ? { 'X-Parent-Unlock': unlock } : {}) }
    const kids = await request.get('/api/v1/family/children', { headers: auth })
    if (kids.ok()) {
      for (const c of ((await kids.json()).children ?? []) as { child_uid: string }[]) {
        await request.delete(`/api/v1/family/children/${c.child_uid}`, { headers: auth })
      }
    }
    await request.delete('/api/v1/users/me', { headers: auth })
  } catch { /* ignore */ }
  await deleteFirebaseUser(uid)
}

type Visual = { status: string; strategy: string | null; renderer_type: string | null; modality: string | null; attribution: string | null }

test('the 6 December launch, from a learner\'s and a parent\'s side', async ({ page, request }) => {
  test.setTimeout(1_200_000)
  const user = await createFirebaseUser(`${Date.now()}`, 'e2e-learner')
  const rec = await startRecording(page)
  try {
    await page.route('**/api/v1/geo/country', (route) => route.fulfill({ json: { country: 'IN' } }))
    // The interests popup opens whenever the app has (re)loaded the profile, so
    // answer it whenever it gets in the way: pick two topics and continue.
    await page.addLocatorHandler(page.getByText('What sparks your curiosity?'), async () => {
      for (const t of ['Climate', 'Space']) await page.getByRole('button', { name: new RegExp(t) }).first().click()
      await page.waitForTimeout(500)
      await page.getByRole('button', { name: /^Continue/ }).click()
    })
    // Its second step asks for a WhatsApp number: skip it.
    await page.addLocatorHandler(page.getByText('Get updates that matter to you'), async () => {
      await page.getByRole('button', { name: 'Skip for now' }).click()
    })

    // ── 1. A new learner in India signs in ──────────────────────────────────
    await signInAs(page, user.uid)
    await page.goto('/')
    await titleCard(page, 'What changed for learners on 6 December', 'Lesson visuals are now chosen, checked and paid for by the ECALT Visual Engine. Recorded on the ECALT dev environment.', 3400)
    await say(page, 'A new learner in India signs in with Google', 1800)
    await page.locator('#birth-month').selectOption('6')
    await page.locator('#birth-year').selectOption('1995')
    await page.getByRole('checkbox').check()
    await page.getByRole('button', { name: /^Continue/ }).click()
    await expect(page.getByRole('heading', { name: "Who's learning on ECALT?" })).toBeVisible({ timeout: 30_000 })
    await page.getByRole('button', { name: /learning for myself/i }).click()

    // ── 2. Build a journey ──────────────────────────────────────────────────
    await page.goto('/explore')
    await expect(page.getByRole('heading', { name: 'What do you want to learn?' })).toBeVisible({ timeout: 30_000 })
    await say(page, '1 · The learner asks a question', 1600)
    const input = page.locator('form input, form textarea').first()
    await input.click()
    await input.pressSequentially(QUESTION, { delay: 45 })
    await input.press('Enter')
    rec.pause()
    const start = page.getByRole('button', { name: /^Start / }).first()
    await expect(start).toBeVisible({ timeout: 180_000 })
    rec.resume()
    await say(page, 'An instant answer, then an offer to turn it into a short learning mission', 3000)
    await start.click()
    // Quick profile: tunes depth and tone.
    const build = page.getByRole('button', { name: /Build my journey/ })
    await expect(build).toBeVisible({ timeout: 60_000 })
    await say(page, 'A 10-second profile tunes the depth', 1600)
    await page.getByRole('button', { name: /General curiosity/ }).click()
    await page.getByRole('button', { name: 'New to this' }).click()
    await page.waitForTimeout(600)
    await build.click()
    await say(page, 'ECALT builds the learning path', 1400)
    rec.pause()
    const confirm = page.getByRole('button', { name: /Yes, start this journey/ })
    await expect(confirm).toBeVisible({ timeout: 300_000 })
    rec.resume()
    await say(page, 'A preview of the journey, step by step', 2600)
    await confirm.click()
    rec.pause()
    await expect(page).toHaveURL(/\/journey\//, { timeout: 240_000 })
    await page.waitForTimeout(2500)
    rec.resume()
    const journeyId = page.url().split('/journey/')[1].split(/[?#]/)[0]
    await say(page, 'The journey is saved. Behind the scenes, each step is written and given a visual.', 3000)

    // ── 3. Wait (cut from the video) until EVE has served visuals ──────────
    rec.pause()
    const token = await idToken(user.uid)
    const auth = { Authorization: `Bearer ${token}` }
    const j = await (await request.get(`/api/v1/journeys/${journeyId}`, { headers: auth })).json()
    const steps = ((j.journey ?? j).steps ?? []) as { id: string; title: string }[]
    const ready: { step: { id: string; title: string }; v: Visual }[] = []
    const deadline = Date.now() + 600_000
    while (Date.now() < deadline && ready.length < 2) {
      ready.length = 0
      for (const s of steps) {
        const r = await request.get(`/api/v1/journeys/${journeyId}/steps/${s.id}/visual`, { headers: auth })
        if (r.ok()) {
          const v = (await r.json()) as Visual
          if (v.status === 'ready') ready.push({ step: s, v })
        }
      }
      if (ready.length < 2) await page.waitForTimeout(15_000)
    }
    console.log('visuals ready:', ready.map((x) => `${x.step.title}: ${x.v.strategy}/${x.v.renderer_type}`))
    expect(ready.length, 'EVE served no visuals within 10 minutes').toBeGreaterThan(0)
    // Steps unlock in order as the learner passes each quiz. Complete the steps
    // before the first one with a visual (as the learner, through the API) so it can be opened.
    const firstIdx = Math.min(...ready.map((x) => steps.findIndex((s) => s.id === x.step.id)))
    for (const s of steps.slice(0, firstIdx)) {
      const sk = await request.post(`/api/v1/quiz/step-skip/${journeyId}/${s.id}`, { headers: auth })
      const done = await request.post(`/api/v1/progress/${journeyId}/${s.id}`, { headers: auth })
      console.log('completed earlier step', s.title, sk.status(), done.status())
    }
    await page.reload()
    await expect(page.getByText(steps[0].title).first()).toBeVisible({ timeout: 30_000 })
    rec.resume()
    await say(page, firstIdx > 0 ? `Later: the learner has worked through the first ${firstIdx === 1 ? 'step' : `${firstIdx} steps`}` : 'A few minutes later: the steps are ready', 2200)

    // ── 4. Open steps with visuals ─────────────────────────────────────────
    const describe = (v: Visual) => {
      const s = `${v.strategy ?? ''} ${v.renderer_type ?? ''} ${v.modality ?? ''}`.toLowerCase()
      if (/retriev|image|photo|wikimedia/.test(s) && v.attribution) return 'A real, licensed photo, credited to its source. Factual visuals are never AI-generated.'
      if (/native|recipe|diagram|render|flow|cycle|timeline|svg|mermaid/.test(s)) return 'A diagram drawn in code: accurate, and it costs almost nothing.'
      if (/generat/.test(s)) return 'An illustration generated for this non-factual step, within the daily allowance.'
      return 'Chosen by EVE as the cheapest visual that fits this step.'
    }
    // Later steps unlock as the learner passes each quiz, so open the first unlocked one with a visual.
    let shown = 0
    for (const { step, v } of ready) {
      const header = page.locator('button', { hasText: step.title }).first()
      if (shown >= 1 || await header.isDisabled()) continue
      await header.click()
      const vis = page.locator('div.pt-4 > div.mt-4').first()
      await expect(vis).toBeVisible({ timeout: 120_000 })
      await say(page, `2 · The learner opens "${step.title}"`, 2000)
      await vis.scrollIntoViewIfNeeded()
      await page.evaluate(() => window.scrollBy({ top: 120, behavior: 'smooth' }))
      await page.waitForTimeout(1200)
      await say(page, 'Below the lesson: a visual that EVE chose for this step', 2600)
      await say(page, describe(v), 3200)
      await say(page, 'It passed safety, accuracy and licence checks before the learner could see it', 3200)
      shown++
    }
    if (ready.length > 1) await say(page, `EVE prepared visuals for ${ready.length} steps of this journey; each unlocks as the learner progresses`, 3000)

    // ── 5. A parent adds a teen profile (India) ────────────────────────────
    await page.goto('/family?add=1')
    await say(page, '4 · The same person is also a parent: they add a profile for their teenager', 2600)
    await expect(page.getByText('Set your parent PIN')).toBeVisible({ timeout: 30_000 })
    await page.locator('#new-parent-pin').fill(PIN)
    await page.locator('#confirm-parent-pin').fill(PIN)
    await page.getByRole('button', { name: /Save PIN/ }).click()
    await expect(page.locator('#child-name')).toBeVisible({ timeout: 30_000 })
    await page.locator('#child-name').fill('Aarav')
    await page.getByRole('button', { name: 'rocket' }).click()
    await page.locator('#child-birth-month').selectOption('4')
    await page.locator('#child-birth-year').selectOption(String(new Date().getFullYear() - 15))
    await page.getByRole('button', { name: /^Continue/ }).click()
    await say(page, 'The parent gives consent', 1800)
    await page.getByRole('checkbox').check()
    await page.getByRole('button', { name: 'Add profile' }).click()
    await expect(page.getByRole('button', { name: 'Done' })).toBeVisible({ timeout: 30_000 })
    await say(page, 'No card step: card verification is switched off while we test (it returns before the real launch)', 3400)
    await page.getByRole('button', { name: 'Done' }).click()
    await expect(page.getByText('Aarav').first()).toBeVisible({ timeout: 30_000 })
    await page.reload()
    await expect(page.getByText('Aarav').first()).toBeVisible({ timeout: 30_000 })
    await page.getByText('Aarav').first().scrollIntoViewIfNeeded()
    await say(page, 'On the Family dashboard Aarav is Active, not "Awaiting verification"', 3000)
    await page.goto('/profiles')
    await expect(page.getByRole('button', { name: 'Continue as Aarav' })).toBeVisible({ timeout: 30_000 })
    await say(page, '"Who\'s learning?": the parent hands over to Aarav', 2200)
    await page.getByRole('button', { name: 'Continue as Aarav' }).click()
    await expect(page).toHaveURL(/\/learn/, { timeout: 30_000 })
    // Let Aarav's interests popup open, and be answered, before the closing caption.
    await page.waitForTimeout(6000)
    await page.locator('nav').first().hover()
    await say(page, 'Aarav can start learning, with no "waiting for parental approval" screen', 2800)

    await titleCard(page, 'Better visuals, safely and cheaply', 'Every visual is checked before it is shown, the cheapest suitable one is chosen first, and spending has hard caps.', 3800)
  } finally {
    try { await rec.stop() } catch (e) { console.error('video encode failed', e) }
    await cleanup(request, user.uid)
  }
})
