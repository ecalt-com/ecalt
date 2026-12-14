import { expect, test } from '@playwright/test'
import fs from 'node:fs'

// GST invoicing (backend plans/global-payments/tax.md). Runs against dev, where
// GST_ENABLED is on with a synthetic GSTIN and invoice INV/26-27/000001 exists
// for a Razorpay test-mode payment made in October 2026.
const MONTH = process.env.E2E_TAX_MONTH || '2026-10'
const INVOICE = process.env.E2E_TAX_INVOICE || 'INV/26-27/000001'
const SHOTS = 'e2e/recordings'

test.describe('GST invoices', () => {
  test('profile shows the Invoices card', async ({ page }) => {
    await page.goto('/profile')
    const card = page.getByTestId('invoices-card')
    await expect(card).toBeVisible({ timeout: 20_000 })
    await expect(card.getByRole('heading', { name: 'Invoices' })).toBeVisible()
    // The test admin has made no purchases on dev: either the empty state or a list.
    await expect(card.getByText(/No invoices yet|Invoice |Credit note /).first()).toBeVisible()
    fs.mkdirSync(SHOTS, { recursive: true })
    await card.screenshot({ path: `${SHOTS}/gst-profile-invoices.png` })
  })

  test('admin Tax tab lists documents and downloads PDF and CSV', async ({ page }) => {
    await page.goto('/admin')
    await page.getByRole('button', { name: 'Tax (GST)' }).click()
    const tab = page.getByTestId('tax-tab')
    await expect(tab).toBeVisible()

    await tab.getByLabel('Month').fill(MONTH)
    const row = tab.getByRole('row').filter({ hasText: INVOICE })
    await expect(row).toBeVisible({ timeout: 20_000 })
    await expect(row).toContainText('CGST + SGST')
    await expect(row).toContainText('₹799.00')
    await expect(tab.getByText('GST invoicing is off')).toHaveCount(0)
    await tab.screenshot({ path: `${SHOTS}/gst-admin-tax-tab.png` })

    // Invoice PDF
    const [pdf] = await Promise.all([
      page.waitForEvent('download'),
      row.getByRole('button', { name: `Download ${INVOICE} as PDF` }).click(),
    ])
    expect(pdf.suggestedFilename()).toBe(`${INVOICE.replace(/\//g, '-')}.pdf`)
    const pdfBytes = fs.readFileSync(await pdf.path())
    expect(pdfBytes.subarray(0, 4).toString()).toBe('%PDF')

    // Register CSV
    const [csv] = await Promise.all([
      page.waitForEvent('download'),
      tab.getByRole('button', { name: /^Register/ }).click(),
    ])
    expect(csv.suggestedFilename()).toBe(`gst-register-${MONTH}.csv`)
    const text = fs.readFileSync(await csv.path(), 'utf8')
    expect(text).toContain(INVOICE)
    expect(text.split('\n')[0]).toContain('place_of_supply')

    // Backfill is idempotent: it reports what it checked and adds nothing.
    const before = await tab.getByRole('row').count()
    await tab.getByLabel('Backfill days').fill('3')
    await tab.getByRole('button', { name: 'Backfill' }).click()
    await expect(tab.getByTestId('backfill-result')).toContainText('Checked', { timeout: 60_000 })
    await expect(tab.getByRole('row')).toHaveCount(before)
  })

  test('pricing shows incl. GST on INR prices', async ({ page }) => {
    await page.goto('/pricing')
    // Wait for prices (geo + plans load async); INR only when served from India.
    await expect(page.getByText(/^(₹|\$)\d+$/).first()).toBeVisible({ timeout: 20_000 })
    const inr = page.getByText(/^₹\d+$/).first()
    test.skip(!(await inr.isVisible()), 'not served INR prices from this location')
    await expect(page.getByText('incl. GST').first()).toBeVisible()
    await page.screenshot({ path: `${SHOTS}/gst-pricing.png` })
  })
})
