// GST tax invoices and credit notes (backend plans/global-payments/tax.md).
import { authHeaders, request } from './api'

export type TaxDocType = 'invoice' | 'credit_note'
export type SupplyType = 'intra_state' | 'inter_state' | 'export_lut' | 'export_igst'

export interface TaxDocument {
  id: string
  doc_type: TaxDocType
  number: string
  issued_at: string
  supplied_at: string
  description: string
  currency: string
  gross_minor: number
  taxable_minor: number
  cgst_minor: number
  sgst_minor: number
  igst_minor: number
  supply_type: SupplyType
  original_document_id: string | null
}

export interface AdminTaxDocument extends TaxDocument {
  uid: string | null
  buyer_name: string | null
  buyer_email: string | null
  buyer_country: string | null
  place_of_supply: string
  provider: 'razorpay' | 'stripe'
  provider_payment_id: string
  provider_refund_id: string | null
  tax_rate_bp: number
  inr_gross_paise: number | null
}

export interface TaxDocumentList<T = TaxDocument> {
  enabled: boolean
  documents: T[]
}

export interface BackfillResult {
  razorpay_payments: number
  razorpay_refunds: number
  stripe_invoices: number
  stripe_refunds: number
  errors: string[]
}

export type TaxReport = 'register' | 'b2cs' | 'exports'

// ── account holder ───────────────────────────────────────────────────────────

export const listMyInvoices = (token: string): Promise<TaxDocumentList> =>
  request('/api/v1/invoices', undefined, token)

export const downloadMyInvoice = (doc: Pick<TaxDocument, 'id' | 'number'>, token: string) =>
  downloadFile(`/api/v1/invoices/${doc.id}/pdf`, token, `${doc.number.replace(/\//g, '-')}.pdf`)

// ── admin ────────────────────────────────────────────────────────────────────

export const adminTaxDocuments = (month: string, token: string): Promise<TaxDocumentList<AdminTaxDocument>> =>
  request(`/api/v1/admin/tax/documents?month=${encodeURIComponent(month)}`, undefined, token)

export const adminDownloadTaxDocument = (doc: Pick<TaxDocument, 'id' | 'number'>, token: string) =>
  downloadFile(`/api/v1/admin/tax/documents/${doc.id}/pdf`, token, `${doc.number.replace(/\//g, '-')}.pdf`)

export const adminDownloadTaxReport = (kind: TaxReport, month: string, token: string) =>
  downloadFile(`/api/v1/admin/tax/reports/${kind}?month=${encodeURIComponent(month)}`, token,
    `gst-${kind}-${month}.csv`)

export const adminTaxBackfill = (days: number, token: string): Promise<BackfillResult> =>
  request(`/api/v1/admin/tax/backfill?days=${days}`, { method: 'POST' }, token)

// ── helpers ──────────────────────────────────────────────────────────────────

/** Fetch a file with the auth headers and save it through a temporary link. */
async function downloadFile(path: string, token: string, fallbackName: string): Promise<void> {
  const res = await fetch(path, { headers: authHeaders(token) })
  if (!res.ok) throw new Error(`Download failed (${res.status})`)
  const blob = await res.blob()
  const match = /filename="([^"]+)"/.exec(res.headers.get('content-disposition') ?? '')
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = match?.[1] ?? fallbackName
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

/** 19900 INR → "₹199.00"; 999 USD → "$9.99". */
export function formatMinor(minor: number, currency: string): string {
  const zeroDecimal = ['JPY', 'KRW', 'VND'].includes(currency.toUpperCase())
  const value = zeroDecimal ? minor : minor / 100
  try {
    return new Intl.NumberFormat(currency.toUpperCase() === 'INR' ? 'en-IN' : 'en-US', {
      style: 'currency', currency: currency.toUpperCase(),
    }).format(value)
  } catch {
    return `${currency.toUpperCase()} ${value.toFixed(zeroDecimal ? 0 : 2)}`
  }
}

export const SUPPLY_LABEL: Record<SupplyType, string> = {
  intra_state: 'CGST + SGST',
  inter_state: 'IGST',
  export_lut: 'Export (LUT, 0%)',
  export_igst: 'Export (IGST)',
}
