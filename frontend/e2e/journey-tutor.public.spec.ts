// Journey page tutor: its right edge lines up with the nav bar's, and it can be
// minimised to a floating button (remembered across reloads). Dev, dark mode.
// Run: npx playwright test e2e/journey-tutor.public.spec.ts --project=public
import { expect, test } from '@playwright/test'
import { adminAuth, createFirebaseUser, deleteFirebaseUser, signInAs } from './signin'
import { loadE2EEnv } from './env'

const env = loadE2EEnv()
const JOURNEY = process.env.E2E_VISUAL_JOURNEY || '9c72fe26-1723-4d59-b7ea-11bbc2b4a400'
const SHOTS = 'e2e/.output/journey-tutor'

async function idToken(uid: string): Promise<string> {
  const customToken = await adminAuth().createCustomToken(uid)
  const res = await fetch(
    `https://identitytoolkit.googleapis.com/v1/accounts:signInWithCustomToken?key=${env.webConfig.apiKey}`,
    { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token: customToken, returnSecureToken: true }) },
  )
  return (await res.json()).idToken as string
}

test('tutor lines up with the nav bar and can be minimised', async ({ page, request }) => {
  test.setTimeout(150_000)
  const learner = await createFirebaseUser(String(Date.now()), 'e2e-learner')
  try {
    const auth = { Authorization: `Bearer ${await idToken(learner.uid)}` }
    await request.post('/api/v1/users', { headers: auth, data: { email: learner.email, display_name: 'E2E Learner', birth_year: 1995, birth_month: 6, country: 'IN' } })
    await request.patch('/api/v1/users/me/intent', { headers: auth, data: { intent: 'self' } })
    await request.patch('/api/v1/users/me/onboarding', { headers: auth })

    for (const width of [1440, 1920]) {
      await page.setViewportSize({ width, height: 900 })
      if (width === 1440) await signInAs(page, learner.uid)
      await page.goto(`/journey/${JOURNEY}`)
      const sidebar = page.getByTestId('tutor-sidebar')
      await expect(sidebar).toBeVisible({ timeout: 30_000 })
      const navRight = await page.getByRole('button', { name: /Sign out/ }).evaluate((el) => el.closest('.glass')!.getBoundingClientRect().right)
      const tutorRight = (await sidebar.boundingBox())!.x + (await sidebar.boundingBox())!.width
      expect(Math.abs(navRight - tutorRight), `tutor right ${tutorRight} vs nav right ${navRight} at ${width}px`).toBeLessThanOrEqual(2)
      await page.screenshot({ path: `${SHOTS}/aligned-${width}.png` })
    }

    // Minimise → floating button; remembered after reload; restore.
    await page.getByRole('button', { name: 'Minimise tutor' }).click()
    await expect(page.getByTestId('tutor-sidebar')).toBeHidden()
    const open = page.getByRole('button', { name: 'Open the AI tutor' })
    await expect(open).toBeVisible()
    await page.screenshot({ path: `${SHOTS}/minimised.png` })
    await page.reload()
    await expect(page.getByRole('button', { name: 'Open the AI tutor' })).toBeVisible({ timeout: 30_000 })
    await expect(page.getByTestId('tutor-sidebar')).toBeHidden()
    await page.getByRole('button', { name: 'Open the AI tutor' }).click()
    await expect(page.getByTestId('tutor-sidebar')).toBeVisible()
    await expect(page.getByRole('button', { name: 'Open the AI tutor' })).toHaveCount(0)
  } finally {
    try { await request.delete('/api/v1/users/me', { headers: { Authorization: `Bearer ${await idToken(learner.uid)}` } }) } catch { /* ignore */ }
    await deleteFirebaseUser(learner.uid)
  }
})
