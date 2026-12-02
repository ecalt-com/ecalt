import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { adminAuth, createFirebaseUser, deleteFirebaseUser, signInAs } from './signin'
import { loadE2EEnv } from './env'

// A recorded, captioned walkthrough of the whole family-profiles v2 feature,
// for demos and review. One continuous video, dark mode, against the dev
// deployment, with a throwaway parent that is deleted at the end.
//   npx playwright test e2e/family-profiles-v2-walkthrough.public.spec.ts --project=public
// The video is copied to e2e/.videos/family-profiles-v2-walkthrough.webm.
const env = loadE2EEnv()
const DIR = path.dirname(fileURLToPath(import.meta.url))
const VIDEO_OUT = path.join(DIR, '.videos', 'family-profiles-v2-walkthrough.webm')
const PIN = '4821'

test.use({
  video: { mode: 'on', size: { width: 1280, height: 900 } },
  viewport: { width: 1280, height: 900 },
})

// A caption pinned to the bottom of the page, so the video explains itself.
// Re-added after every navigation because a reload clears the DOM.
async function say(page: Page, text: string, hold = 2200) {
  await page.evaluate((t) => {
    let el = document.getElementById('e2e-caption')
    if (!el) {
      el = document.createElement('div')
      el.id = 'e2e-caption'
      el.style.cssText = 'position:fixed;left:50%;bottom:28px;transform:translateX(-50%);z-index:2147483647;max-width:78%;'
        + 'padding:12px 22px;border-radius:14px;background:rgba(15,15,30,.94);color:#fff;'
        + 'font:600 17px/1.35 system-ui,sans-serif;border:1px solid rgba(139,92,246,.7);'
        + 'box-shadow:0 8px 30px rgba(0,0,0,.55);text-align:center;pointer-events:none'
      document.body.appendChild(el)
    }
    el.textContent = t
  }, text)
  await page.waitForTimeout(hold)
}

async function idToken(uid: string): Promise<string> {
  const customToken = await adminAuth().createCustomToken(uid)
  const res = await fetch(
    `https://identitytoolkit.googleapis.com/v1/accounts:signInWithCustomToken?key=${env.webConfig.apiKey}`,
    { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token: customToken, returnSecureToken: true }) },
  )
  return (await res.json()).idToken as string
}

async function unlockFor(request: APIRequestContext, token: string) {
  const r = await request.post('/api/v1/family/pin/verify', {
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }, data: { pin: PIN },
  })
  return (await r.json()).unlock_token as string
}

async function cleanup(request: APIRequestContext, uid: string, childUids: string[]) {
  try {
    const token = await idToken(uid)
    const unlock = await unlockFor(request, token)
    const auth = { Authorization: `Bearer ${token}`, 'X-Parent-Unlock': unlock }
    for (const c of childUids) await request.delete(`/api/v1/family/children/${c}`, { headers: auth })
    await request.delete('/api/v1/users/me', { headers: auth })
  } catch { /* ignore */ }
  await deleteFirebaseUser(uid)
}

async function enterPin(page: Page) {
  await page.locator('input[type=password]').fill(PIN)
  await page.keyboard.press('Enter')
}

test('family profiles v2: the whole feature, start to finish', async ({ page, request }) => {
  test.setTimeout(300_000)
  const user = await createFirebaseUser(`${Date.now()}`, 'e2e-demo')
  const children: string[] = []
  try {
    // A US location keeps the demo teens active at once (no card check).
    await page.route('**/api/v1/geo/country', (route) => route.fulfill({ json: { country: 'US' } }))

    // ── 1. A new adult signs in ─────────────────────────────────────────────
    await signInAs(page, user.uid)
    await page.goto('/')
    await say(page, '1 · A parent signs in with Google for the first time')
    await page.locator('#birth-month').selectOption('6')
    await page.locator('#birth-year').selectOption('1985')
    await page.getByRole('checkbox').check()
    await say(page, 'We confirm they are an adult', 1500)
    await page.getByRole('button', { name: /^Continue/ }).click()

    // ── 2. "Who's learning?" ────────────────────────────────────────────────
    await expect(page.getByRole('heading', { name: "Who's learning on ECALT?" })).toBeVisible({ timeout: 30_000 })
    await say(page, '2 · One question: learning for myself, or setting up a child?', 3000)
    await page.getByRole('button', { name: /I'm a parent creating a child profile/ }).click()

    // ── 3. Parent PIN, then the first child profile ────────────────────────
    await expect(page.getByText('Set your parent PIN')).toBeVisible({ timeout: 30_000 })
    await say(page, '3 · The parent sets a PIN. It guards the parent profile and family settings.', 2600)
    await page.locator('#new-parent-pin').fill(PIN)
    await page.locator('#confirm-parent-pin').fill(PIN)
    await page.getByRole('button', { name: /Save PIN/ }).click()

    await expect(page.locator('#child-name')).toBeVisible({ timeout: 30_000 })
    await say(page, 'Add a child profile: no email, no password for the child', 2400)
    await page.locator('#child-name').fill('Emma')
    await page.getByRole('button', { name: 'fox' }).click()
    await page.locator('#child-birth-month').selectOption('3')
    await page.locator('#child-birth-year').selectOption(String(new Date().getFullYear() - 15))
    await page.waitForTimeout(800)
    await page.getByRole('button', { name: /^Continue/ }).click()
    await say(page, 'The parent reviews what is collected and gives consent', 2600)
    await page.getByRole('checkbox').check()
    await page.getByRole('button', { name: 'Add profile' }).click()
    await expect(page.getByRole('button', { name: 'Done' })).toBeVisible({ timeout: 30_000 })
    await say(page, 'Emma has her own profile', 1800)

    // A second child, added through the API to keep the video short.
    const token = await idToken(user.uid)
    const unlock = await unlockFor(request, token)
    const emma = await request.get('/api/v1/family/children', { headers: { Authorization: `Bearer ${token}`, 'X-Parent-Unlock': unlock } })
    children.push(...((await emma.json()).children as { child_uid: string }[]).map((c) => c.child_uid))
    const liam = await request.post('/api/v1/family/children', {
      headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json', 'X-Parent-Unlock': unlock },
      data: { display_name: 'Liam', birth_year: new Date().getFullYear() - 14, birth_month: 5, country: 'US', avatar: 'rocket' },
    })
    expect(liam.ok(), await liam.text()).toBeTruthy()
    children.push((await liam.json()).child_uid as string)

    await page.getByRole('button', { name: 'Done' }).click()

    // ── 4. The picker ──────────────────────────────────────────────────────
    await expect(page).toHaveURL(/\/profiles/, { timeout: 30_000 })
    await page.reload()
    await expect(page.getByRole('button', { name: 'Continue as Liam' })).toBeVisible({ timeout: 30_000 })
    await say(page, '4 · "Who\'s learning?": Continue as the parent, Emma or Liam', 3000)

    // ── 5. Enter Emma's profile ────────────────────────────────────────────
    await page.getByRole('button', { name: 'Continue as Emma' }).click()
    await expect(page).toHaveURL(/\/learn/, { timeout: 30_000 })
    // A child profile has its own onboarding: interests only, no phone number asked.
    await expect(page.getByText('What sparks your curiosity?')).toBeVisible({ timeout: 30_000 })
    await say(page, '5 · Emma gets her own onboarding: interests only, no phone number', 2800)
    await page.getByRole('button', { name: 'Skip for now' }).click()
    await expect(page.getByText('What sparks your curiosity?')).toHaveCount(0, { timeout: 30_000 })
    await page.goto('/learn')
    await say(page, 'Emma\'s profile: her own progress, chats, badges and recommendations', 2800)
    await say(page, 'No Family or Admin links. A notice tells her what her parent can see.', 2800)

    // ── 6. Every new launch shows the picker again ─────────────────────────
    await page.evaluate(() => sessionStorage.clear()) // what a new window or tab starts with
    await page.reload()
    await expect(page).toHaveURL(/\/profiles/, { timeout: 30_000 })
    await say(page, '6 · A new session always opens the picker again', 3000)

    // ── 7. Back to the parent: needs the PIN ───────────────────────────────
    await page.getByRole('button', { name: /Continue as E2E/ }).click()
    await say(page, '7 · Going back to the parent profile needs the PIN', 1800)
    await enterPin(page)
    await expect(page).toHaveURL(/\/learn/, { timeout: 30_000 })
    await expect(page.getByRole('link', { name: /Family/ })).toBeVisible({ timeout: 30_000 })
    await say(page, 'The parent sees the Family link again', 2000)
    // The parent's own interests are asked now, the first time they open their own profile.
    await expect(page.getByText('What sparks your curiosity?')).toBeVisible({ timeout: 30_000 })
    await say(page, 'The parent\'s own onboarding comes now, separate from the children\'s', 2600)
    await page.getByRole('button', { name: 'Skip for now' }).click()
    await expect(page.getByText('What sparks your curiosity?')).toHaveCount(0, { timeout: 30_000 })

    // ── 8. Parent controls: what Emma can use ──────────────────────────────
    await page.goto('/family')
    await say(page, '8 · The Family dashboard lists the children', 2200)
    await page.getByRole('link', { name: /View activity & settings/ }).first().click() // Emma is listed first
    await page.getByRole('button', { name: /^settings$/i }).click()
    await expect(page.getByText('What Emma can use')).toBeVisible({ timeout: 30_000 })
    await say(page, 'Parent-approved features: switch off anything for this profile', 3000)
    await page.getByRole('switch', { name: 'Explore' }).click()
    await expect(page.getByRole('switch', { name: 'Explore' })).toHaveAttribute('aria-checked', 'false', { timeout: 15_000 })
    await say(page, 'Explore is now off for Emma. It applies immediately.', 2600)

    // Rename the profile.
    await page.getByRole('button', { name: 'Edit', exact: true }).click()
    await page.locator('#profile-name').fill('Emma R')
    await page.getByRole('button', { name: 'owl' }).click()
    await say(page, 'The parent can rename a child and change the picture', 2200)
    await page.getByRole('button', { name: 'Save', exact: true }).click()
    await expect(page.getByText('Emma R').first()).toBeVisible({ timeout: 15_000 })

    // ── 9. Emma now sees the restriction ───────────────────────────────────
    await page.goto('/profiles')
    await expect(page.getByRole('button', { name: 'Continue as Emma' })).toBeVisible({ timeout: 30_000 })
    await say(page, '9 · The picker shows the new name and picture', 2400)
    await page.getByRole('button', { name: 'Continue as Emma' }).click()
    await expect(page).toHaveURL(/\/learn/, { timeout: 30_000 })
    await expect(page.getByRole('link', { name: 'Explore', exact: true })).toHaveCount(0)
    await say(page, 'Explore has disappeared from Emma\'s menu', 2400)
    await page.goto('/explore')
    await expect(page.getByRole('heading', { name: 'Explore is turned off' })).toBeVisible({ timeout: 30_000 })
    await say(page, 'Opening it directly explains why. The server refuses it too.', 3200)

    await say(page, 'One Google login. Separate profiles. The parent stays in control.', 3500)
  } finally {
    await page.close()
    try {
      fs.mkdirSync(path.dirname(VIDEO_OUT), { recursive: true })
      await page.video()?.saveAs(VIDEO_OUT)
    } catch { /* the Playwright output folder still has the video */ }
    await cleanup(request, user.uid, children)
  }
})
