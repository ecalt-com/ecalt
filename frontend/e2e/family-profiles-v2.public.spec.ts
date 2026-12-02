import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { adminAuth, createFirebaseUser, deleteFirebaseUser, signInAs } from './signin'
import { bypassHeaders, loadE2EEnv } from './env'

// Family profiles v2 (backend/plans/family-profiles/netflix-profiles-v2.md):
// the sign-up "who's learning" question, the picker on every launch, per-child
// feature switches enforced by the API, and editing a profile.
// Uses a throwaway ecalt-dev Firebase user per test and deletes its family
// afterwards. Dark mode comes from the Playwright config.
const env = loadE2EEnv()
const PIN = '4821'

test.use({ viewport: { width: 1280, height: 900 } })

// An ID token for API setup, minted without a browser.
async function idToken(uid: string): Promise<string> {
  const customToken = await adminAuth().createCustomToken(uid)
  const res = await fetch(
    `https://identitytoolkit.googleapis.com/v1/accounts:signInWithCustomToken?key=${env.webConfig.apiKey}`,
    { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token: customToken, returnSecureToken: true }) },
  )
  return (await res.json()).idToken as string
}

async function post(request: APIRequestContext, token: string, path: string, data: unknown, extra: Record<string, string> = {}) {
  return request.post(path, { headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json', ...extra }, data: data as object })
}

// A parent with a PIN and one active teen profile, created through the API.
async function seedFamily(request: APIRequestContext, uid: string, email: string) {
  const token = await idToken(uid)
  const year = new Date().getFullYear() - 15
  const up = await post(request, token, '/api/v1/users', { email, display_name: 'E2E Parent', birth_year: 1985, birth_month: 6, country: 'US' })
  expect(up.ok(), await up.text()).toBeTruthy()
  const pin = await post(request, token, '/api/v1/family/pin', { pin: PIN })
  expect(pin.ok(), await pin.text()).toBeTruthy()
  const unlock = await post(request, token, '/api/v1/family/pin/verify', { pin: PIN })
  const unlockToken = (await unlock.json()).unlock_token as string
  const child = await post(request, token, '/api/v1/family/children',
    { display_name: 'Emma', birth_year: year, birth_month: 3, country: 'US', avatar: 'fox' },
    { 'X-Parent-Unlock': unlockToken })
  expect(child.ok(), await child.text()).toBeTruthy()
  const childUid = (await child.json()).child_uid as string
  return { token, unlockToken, childUid }
}

// Remove the throwaway family from the dev DB (profile, then account), then the
// Firebase user. Best effort: a half-built family must not mask the real failure.
async function cleanup(request: APIRequestContext, uid: string, childUid?: string) {
  try {
    const token = await idToken(uid)
    const unlock = await post(request, token, '/api/v1/family/pin/verify', { pin: PIN })
    const headers: Record<string, string> = unlock.ok() ? { 'X-Parent-Unlock': (await unlock.json()).unlock_token } : {}
    const auth = { Authorization: `Bearer ${token}`, ...headers }
    if (childUid) await request.delete(`/api/v1/family/children/${childUid}`, { headers: auth })
    await request.delete('/api/v1/users/me', { headers: auth })
  } catch { /* ignore */ }
  await deleteFirebaseUser(uid)
}

async function enterPin(page: Page) {
  await page.locator('input[type=password]').fill(PIN)
  await page.keyboard.press('Enter')
}

test('a new parent is asked who is learning and lands on the picker', async ({ page, request }) => {
  test.setTimeout(180_000)
  const user = await createFirebaseUser(`${Date.now()}`, 'e2e-intent')
  try {
    await signInAs(page, user.uid)
    await page.goto('/')

    // New account: birth year first, then the intent question.
    await page.locator('#birth-month').selectOption('6')
    await page.locator('#birth-year').selectOption('1985')
    await page.getByRole('checkbox').check()
    await page.getByRole('button', { name: /^Continue/ }).click()

    await expect(page.getByRole('heading', { name: "Who's learning on ECALT?" })).toBeVisible({ timeout: 30_000 })
    await page.getByRole('button', { name: /I'm a parent creating a child profile/ }).click()

    // The intent answer sends the parent into the add-a-child wizard.
    await expect(page).toHaveURL(/\/family\?add=1/)
    await expect(page.getByText('Set your parent PIN')).toBeVisible({ timeout: 30_000 })
  } finally {
    await cleanup(request, user.uid)
  }
})

test('"learning for myself" skips the family flow and is not asked again', async ({ page, request }) => {
  test.setTimeout(180_000)
  const user = await createFirebaseUser(`${Date.now()}`, 'e2e-self')
  try {
    await signInAs(page, user.uid)
    await page.goto('/')
    await page.locator('#birth-month').selectOption('6')
    await page.locator('#birth-year').selectOption('1985')
    await page.getByRole('checkbox').check()
    await page.getByRole('button', { name: /^Continue/ }).click()

    await page.getByRole('button', { name: /I'm learning for myself/ }).click()
    await expect(page.getByText('What sparks your curiosity?')).toBeVisible({ timeout: 30_000 })
    await expect(page).not.toHaveURL(/\/family/)

    await page.reload()
    await expect(page.getByRole('heading', { name: "Who's learning on ECALT?" })).toHaveCount(0)
  } finally {
    await cleanup(request, user.uid)
  }
})

test('every new session opens the picker; a reload keeps the profile', async ({ page, browser, request }) => {
  test.setTimeout(180_000)
  const user = await createFirebaseUser(`${Date.now()}`, 'e2e-picker')
  let childUid = ''
  try {
    ;({ childUid } = await seedFamily(request, user.uid, user.email))
    await signInAs(page, user.uid)
    await page.goto('/learn')

    // First launch: no choice yet, so the picker.
    await expect(page).toHaveURL(/\/profiles/, { timeout: 30_000 })
    await expect(page.getByRole('button', { name: 'Continue as Emma' })).toBeVisible()
    await page.getByRole('button', { name: 'Continue as Emma' }).click()
    await expect(page).toHaveURL(/\/learn/, { timeout: 30_000 })

    // A reload in the same tab stays in Emma's profile.
    await page.reload()
    await expect(page).toHaveURL(/\/learn/)
    await expect(page.getByRole('link', { name: /Family/ })).toHaveCount(0)

    // A fresh session with the same login (new tab/window) shows the picker again.
    const ctx = await browser.newContext({
      storageState: await page.context().storageState({ indexedDB: true }),
      extraHTTPHeaders: bypassHeaders(env),
      colorScheme: 'dark',
    })
    const second = await ctx.newPage()
    await second.goto('/learn')
    await expect(second).toHaveURL(/\/profiles/, { timeout: 30_000 })
    await ctx.close()

    // Leaving the child's profile needs the parent PIN.
    await page.goto('/profiles')
    await page.getByRole('button', { name: /Continue as E2E/ }).click()
    await enterPin(page)
    await expect(page).toHaveURL(/\/learn/, { timeout: 30_000 })
    await expect(page.getByRole('link', { name: /Family/ })).toBeVisible()
  } finally {
    await cleanup(request, user.uid, childUid)
  }
})

test('a feature the parent turns off is hidden and refused by the API', async ({ page, request }) => {
  test.setTimeout(180_000)
  const user = await createFirebaseUser(`${Date.now()}`, 'e2e-feature')
  let childUid = ''
  try {
    const { token, unlockToken, childUid: cu } = await seedFamily(request, user.uid, user.email)
    childUid = cu

    const patch = await request.patch(`/api/v1/family/children/${childUid}/settings`, {
      headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json', 'X-Parent-Unlock': unlockToken },
      data: { features: { explore: false } },
    })
    expect(patch.ok(), await patch.text()).toBeTruthy()
    expect((await patch.json()).settings.features.explore).toBe(false)

    // Server-side: Emma's request is refused, and the parent's own is not.
    const asEmma = await post(request, token, '/api/v1/explore/preview', { question: 'why is the sky blue' }, { 'X-Profile-Id': childUid })
    expect(asEmma.status()).toBe(403)
    expect((await asEmma.json()).detail).toMatchObject({ error: 'feature_disabled', feature: 'explore' })
    const asParent = await post(request, token, '/api/v1/explore/preview', { question: '' })
    expect(asParent.status()).not.toBe(403) // 400 empty question: past the feature gate

    // Unknown features are rejected.
    const bad = await request.patch(`/api/v1/family/children/${childUid}/settings`, {
      headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json', 'X-Parent-Unlock': unlockToken },
      data: { features: { hacking: true } },
    })
    expect(bad.status()).toBe(400)

    // UI: in Emma's profile the Explore link is gone and the page explains why.
    await signInAs(page, user.uid)
    await page.goto('/profiles')
    await page.getByRole('button', { name: 'Continue as Emma' }).click()
    await expect(page).toHaveURL(/\/learn/, { timeout: 30_000 })
    await expect(page.getByRole('link', { name: 'Explore', exact: true })).toHaveCount(0)
    await page.goto('/explore')
    await expect(page.getByRole('heading', { name: 'Explore is turned off' })).toBeVisible({ timeout: 30_000 })

    // Community journeys default to off for an under-13; this teen has them on,
    // and the response is never publicly cacheable for a signed-in caller.
    const market = await request.get('/api/v1/journeys/marketplace', {
      headers: { Authorization: `Bearer ${token}`, 'X-Profile-Id': childUid },
    })
    expect(market.status()).toBe(200)
    expect(market.headers()['cache-control']).toContain('private')
  } finally {
    await cleanup(request, user.uid, childUid)
  }
})

test('a parent can rename a child and change the avatar', async ({ page, request }) => {
  test.setTimeout(180_000)
  const user = await createFirebaseUser(`${Date.now()}`, 'e2e-edit')
  let childUid = ''
  try {
    const { token, unlockToken, childUid: cu } = await seedFamily(request, user.uid, user.email)
    childUid = cu
    const edit = await request.patch(`/api/v1/family/children/${childUid}/profile`, {
      headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json', 'X-Parent-Unlock': unlockToken },
      data: { display_name: 'Emmeline', avatar: 'owl' },
    })
    expect(edit.ok(), await edit.text()).toBeTruthy()

    const badAvatar = await request.patch(`/api/v1/family/children/${childUid}/profile`, {
      headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json', 'X-Parent-Unlock': unlockToken },
      data: { avatar: 'nope' },
    })
    expect(badAvatar.status()).toBe(400)

    await signInAs(page, user.uid)
    await page.goto('/profiles')
    await expect(page.getByRole('button', { name: 'Continue as Emmeline' })).toBeVisible({ timeout: 30_000 })
  } finally {
    await cleanup(request, user.uid, childUid)
  }
})
