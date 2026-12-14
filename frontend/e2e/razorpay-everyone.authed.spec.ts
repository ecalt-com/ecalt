import { expect, test } from '@playwright/test'
import fs from 'node:fs'

// Razorpay for everyone (backend plans/global-payments/README.md, D1b). Dev runs
// PAYMENT_GATEWAY=razorpay. From India the checkout is Razorpay in INR; the
// Razorpay window must open with the plan's amount. (Paying is not attempted:
// Razorpay blocks test payments until ecalt-dev.vercel.app is a registered
// website, pending task T1.)
const SHOTS = 'e2e/recordings'

test('config reports Razorpay for everyone', async ({ request }) => {
  const res = await request.get('/api/v1/subscriptions/config')
  expect(res.ok()).toBeTruthy()
  expect((await res.json()).payment_gateway).toBe('razorpay')
})

test('pricing checkout opens Razorpay in the visitor currency', async ({ page }) => {
  await page.goto('/pricing')
  const price = page.getByText(/^(₹|\$)\d+$/).first()
  await expect(price).toBeVisible({ timeout: 20_000 })
  const inr = (await price.innerText()).startsWith('₹')

  await expect(page.getByText(inr
    ? 'All prices in INR · Cancel anytime · Powered by Razorpay'
    : 'All prices in USD · Cancel anytime · Powered by Razorpay')).toBeVisible()

  const checkout = page.waitForResponse(r => r.url().includes('/api/v1/subscriptions/checkout'))
  await page.getByRole('button', { name: 'Get started' }).first().click()
  const body = await (await checkout).json()
  expect(body.gateway).toBe('razorpay')
  expect(body.currency).toBe(inr ? 'INR' : 'USD')

  // Razorpay Checkout renders in an iframe from checkout.razorpay.com.
  const frame = page.locator('iframe.razorpay-checkout-frame')
  await expect(frame).toBeVisible({ timeout: 20_000 })
  fs.mkdirSync(SHOTS, { recursive: true })
  await page.waitForTimeout(2500)
  await page.screenshot({ path: `${SHOTS}/razorpay-everyone-checkout.png` })
})
