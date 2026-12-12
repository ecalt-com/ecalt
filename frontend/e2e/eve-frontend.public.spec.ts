// EVE frontend acceptance (backend/plans/eve-visual-engine/frontend-changes.md), on dev, dark mode.
//
//  1. Admin: the Visual Engine and Reach Content tabs load; every new diagram
//     type is checked by the server and drawn, its aria-label equals the
//     server's alt text; a recipe with a wrong maths step is refused.
//  2. Learner → admin: a fresh learner opens a lesson step with a diagram (the
//     page must not overflow sideways), reports it, and it disappears; the
//     admin approves it in the review queue and it is served again.
//
// Run: npx playwright test e2e/eve-frontend.public.spec.ts --project=public
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { adminAuth, createFirebaseUser, deleteFirebaseUser, signInAs } from './signin'
import { bypassHeaders, loadE2EEnv } from './env'

const env = loadE2EEnv()
// A dev journey whose step 2 has a ready native diagram (see the spec header).
const JOURNEY = process.env.E2E_VISUAL_JOURNEY || '9c72fe26-1723-4d59-b7ea-11bbc2b4a400'
const PATTERNS = ['equation_reveal', 'plot', 'number_line', 'scale_compare', 'trajectory', 'cutaway', 'map_overlay']
const SHOTS = 'e2e/.output/eve-frontend'

test.use({ viewport: { width: 1280, height: 900 } })
test.describe.configure({ mode: 'serial' })

async function idToken(uid: string): Promise<string> {
  const customToken = await adminAuth().createCustomToken(uid)
  const res = await fetch(
    `https://identitytoolkit.googleapis.com/v1/accounts:signInWithCustomToken?key=${env.webConfig.apiKey}`,
    { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token: customToken, returnSecureToken: true }) },
  )
  return (await res.json()).idToken as string
}

async function adminUid(): Promise<string> {
  return env.userUid || (await adminAuth().getUserByEmail(env.userEmail)).uid
}

async function openAdmin(page: Page) {
  await signInAs(page, await adminUid())
  await page.goto('/admin')
  // An admin account with family profiles is sent to the picker first.
  if (/\/profiles/.test(page.url()) || await page.getByText("Who's learning?").isVisible().catch(() => false)) {
    await page.getByRole('button').first().click()
    await page.goto('/admin')
  }
  await expect(page.getByRole('button', { name: 'Visual Engine' })).toBeVisible({ timeout: 30_000 })
}

test('admin: Visual Engine and Reach Content tabs, every diagram type drawn with its alt text', async ({ page }) => {
  test.setTimeout(180_000)
  await openAdmin(page)
  await page.getByRole('button', { name: 'Visual Engine' }).click()

  // Budget & switches
  await expect(page.getByTestId('eve-budget')).toBeVisible({ timeout: 30_000 })
  await expect(page.getByTestId('eve-kill-switches')).toContainText('track:B')
  await expect(page.getByTestId('eve-knobs')).toContainText('pool_share_pct')
  await page.screenshot({ path: `${SHOTS}/01-budget.png`, fullPage: true })

  // Diagram types: server-checked, drawn, aria-label == alt text
  await page.getByRole('button', { name: 'Diagram types' }).click()
  await expect(page.getByTestId('eve-templates')).toBeVisible()
  for (const p of PATTERNS) {
    const card = page.getByTestId(`template-${p}`)
    const root = card.getByTestId('visual-root')
    await expect(root).toBeVisible({ timeout: 30_000 })
    await expect(root).toHaveAttribute('data-renderer', p)
    const alt = (await card.getByTestId('alt-text').textContent())?.trim()
    expect(alt, `${p} has alt text`).toBeTruthy()
    await expect(root).toHaveAttribute('aria-label', alt!)
    await expect(root).toHaveAttribute('role', /^(img|figure)$/)
    if (p === 'map_overlay') await expect(card.locator('svg path').nth(20)).toBeAttached({ timeout: 30_000 }) // countries loaded
    await card.scrollIntoViewIfNeeded()
    await page.waitForTimeout(p === 'trajectory' || p === 'equation_reveal' ? 3500 : 400) // let motion finish
    await card.screenshot({ path: `${SHOTS}/template-${p}.png` })
  }

  // A wrong step is refused by the server's maths check.
  const eq = page.getByTestId('template-equation_reveal')
  await eq.getByRole('button', { name: 'Edit recipe' }).click()
  await eq.getByRole('textbox').fill(JSON.stringify({ title: 'Wrong', steps: [
    { expression: '2x + 3 = 7', explanation: 'a' }, { expression: 'x = 5', explanation: 'b' }] }))
  await eq.getByTestId('check-equation_reveal').click()
  await expect(eq.getByRole('status')).toContainText('does not follow', { timeout: 15_000 })

  // Routing, review queue, freshness
  await page.getByRole('button', { name: 'Routing' }).click()
  await expect(page.getByTestId('t0-t1-share')).toBeVisible({ timeout: 30_000 })
  await page.screenshot({ path: `${SHOTS}/02-routing.png` })
  await page.getByRole('button', { name: 'Review queue' }).click()
  await expect(page.getByTestId('eve-review')).toBeVisible({ timeout: 30_000 })
  await page.getByRole('button', { name: 'Freshness & atoms' }).click()
  await expect(page.getByTestId('eve-freshness')).toBeVisible({ timeout: 30_000 })
  await page.screenshot({ path: `${SHOTS}/03-freshness.png`, fullPage: true })

  // Reach content: publisher status says nothing posts from dev.
  await page.getByRole('button', { name: 'Reach Content' }).click()
  await expect(page.getByTestId('reach-publisher')).toContainText(/telegram/i, { timeout: 30_000 })
  await expect(page.getByTestId('reach-publisher')).toContainText('dry run')
  await expect(page.getByTestId('reach-packs')).toBeVisible()
  await page.screenshot({ path: `${SHOTS}/04-reach.png`, fullPage: true })
})

async function bootstrapLearner(request: APIRequestContext, uid: string, email: string) {
  const token = await idToken(uid)
  const auth = { Authorization: `Bearer ${token}` }
  const u = await request.post('/api/v1/users', { headers: auth, data: { email, display_name: 'E2E Learner', birth_year: 1995, birth_month: 6, country: 'IN' } })
  expect(u.ok(), await u.text()).toBeTruthy()
  await request.patch('/api/v1/users/me/intent', { headers: auth, data: { intent: 'self' } })
  await request.patch('/api/v1/users/me/onboarding', { headers: auth })
  return auth
}

test('learner reports a diagram, it is taken down, the admin restores it', async ({ page, browser, request }) => {
  test.setTimeout(240_000)
  const learner = await createFirebaseUser(String(Date.now()), 'e2e-learner')
  try {
    const auth = await bootstrapLearner(request, learner.uid, learner.email)

    // Which step has a ready diagram? Complete the steps before it (as the learner) so it is unlocked.
    const journey = await (await request.get(`/api/v1/journeys/${JOURNEY}`, { headers: auth })).json()
    const steps = journey.steps as { id: string; title: string }[]
    let target: { id: string; title: string } | null = null
    let visual: { vlo_id: string; alt_text: string; renderer_type: string } | null = null
    for (const s of steps) {
      const v = await (await request.get(`/api/v1/journeys/${JOURNEY}/steps/${s.id}/visual`, { headers: auth })).json()
      if (v.status === 'ready' && v.renderer_type) { target = s; visual = v; break }
    }
    expect(target, 'the fixture journey still has a ready diagram').not.toBeNull()
    for (const s of steps.slice(0, steps.indexOf(target!))) {
      await request.post(`/api/v1/quiz/step-skip/${JOURNEY}/${s.id}`, { headers: auth })
      await request.post(`/api/v1/progress/${JOURNEY}/${s.id}`, { headers: auth })
    }

    // Narrow window: before the min-w-0 fix a long flow pushed the page sideways here.
    await page.setViewportSize({ width: 1000, height: 860 })
    await page.addLocatorHandler(page.getByText('What sparks your curiosity?'), async () => {
      await page.getByRole('button', { name: 'Skip for now' }).click()
    })
    await signInAs(page, learner.uid)
    await page.goto(`/journey/${JOURNEY}`)
    await page.locator('button', { hasText: target!.title }).first().click()
    const root = page.getByTestId('visual-root').first()
    await expect(root).toBeVisible({ timeout: 120_000 })
    await expect(root).toHaveAttribute('aria-label', visual!.alt_text)
    await root.scrollIntoViewIfNeeded()
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
    expect(overflow, 'page does not scroll sideways').toBeLessThanOrEqual(1)
    await page.screenshot({ path: `${SHOTS}/05-learner-visual.png` })
    // Phone width: the diagram scrolls inside its card, the page does not.
    await page.setViewportSize({ width: 375, height: 812 })
    await page.waitForTimeout(800) // let the layout settle after the resize
    await root.scrollIntoViewIfNeeded()
    await expect(root).toContainText(/\S/) // the diagram drew something
    const phoneOverflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
    expect(phoneOverflow, 'no sideways scroll at 375px').toBeLessThanOrEqual(1)
    await page.screenshot({ path: `${SHOTS}/05b-learner-visual-375.png` })
    await page.setViewportSize({ width: 1000, height: 860 })

    // Report it.
    await page.getByRole('button', { name: 'Report a problem' }).click()
    await page.getByRole('button', { name: 'This is confusing' }).click()
    await page.getByLabel('More detail (optional)').fill('E2E test report, please approve')
    await page.screenshot({ path: `${SHOTS}/06-report-form.png` })
    await page.getByRole('button', { name: 'Send report' }).click()
    await expect(page.getByText("Thanks, we've taken it down while we check it.")).toBeVisible({ timeout: 15_000 })
    await expect(page.getByTestId('visual-root')).toHaveCount(0)
    await page.screenshot({ path: `${SHOTS}/07-taken-down.png` })
    const after = await (await request.get(`/api/v1/journeys/${JOURNEY}/steps/${target!.id}/visual`, { headers: auth })).json()
    expect(after.status).toBe('unavailable')

    // The admin finds it in the review queue, sees the report and approves it.
    const ctx = await browser.newContext({ extraHTTPHeaders: bypassHeaders(env), colorScheme: 'dark', viewport: { width: 1280, height: 900 }, baseURL: env.baseURL })
    const admin = await ctx.newPage()
    try {
      await openAdmin(admin)
      await admin.getByRole('button', { name: 'Visual Engine' }).click()
      await admin.getByRole('button', { name: 'Review queue' }).click()
      const item = admin.locator(`[data-testid="qa-item"][data-vlo="${visual!.vlo_id}"]`)
      await expect(item).toBeVisible({ timeout: 30_000 })
      await expect(item).toContainText('This is confusing')
      await expect(item).toContainText('E2E test report')
      await item.scrollIntoViewIfNeeded()
      await admin.screenshot({ path: `${SHOTS}/08-review-queue.png` })
      await item.getByLabel('Decision reason').fill('E2E: fine, restoring')
      await item.getByTestId('qa-approve').click()
      await expect(admin.getByText('Approved: learners can see it now.')).toBeVisible({ timeout: 15_000 })
      await expect(item).toHaveCount(0)
    } finally {
      await ctx.close()
    }

    const restored = await (await request.get(`/api/v1/journeys/${JOURNEY}/steps/${target!.id}/visual`, { headers: auth })).json()
    expect(restored.status).toBe('ready')
    expect(restored.vlo_id).toBe(visual!.vlo_id)
  } finally {
    try { await request.delete('/api/v1/users/me', { headers: { Authorization: `Bearer ${await idToken(learner.uid)}` } }) } catch { /* ignore */ }
    await deleteFirebaseUser(learner.uid)
  }
})
