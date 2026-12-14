import { confirmCardVerification, startCardVerification, type RazorpayCardCheck } from './familyApi'
import { loadRazorpayScript, type RazorpayOrderResponse } from './razorpay'

/** Outcome of runCardCheck. 'redirected': the browser is leaving for Stripe. */
export type CardCheckResult = 'verified' | 'redirected' | 'cancelled'

export class CardCheckError extends Error {}

/** Start the parental card check for a child and finish it where possible.
 *  - Stripe: redirects; /family confirms on the way back (verify_session param).
 *  - Razorpay: opens Razorpay Checkout in the page, confirms, and the server
 *    refunds the INR 1 / USD 1 at once.
 *  - Paying parent: verified straight away (the URL just reloads /family). */
export async function runCardCheck(
  childUid: string,
  getToken: () => Promise<string | null>,
  prefillEmail?: string | null,
): Promise<CardCheckResult> {
  const token = await getToken()
  if (!token) throw new CardCheckError('Session expired — please sign in again.')
  const res = await startCardVerification(childUid, token)

  if ('gateway' in res && res.gateway === 'razorpay') {
    return openRazorpayCheck(childUid, res, getToken, prefillEmail)
  }
  if ('status' in res && res.status === 'verified') return 'verified'
  window.location.href = (res as { checkout_url: string }).checkout_url
  return 'redirected'
}

async function openRazorpayCheck(
  childUid: string,
  order: RazorpayCardCheck,
  getToken: () => Promise<string | null>,
  prefillEmail?: string | null,
): Promise<CardCheckResult> {
  if (!(await loadRazorpayScript())) throw new CardCheckError('Could not load Razorpay. Check your connection.')
  const amount = order.currency === 'INR' ? `₹${order.amount / 100}` : `$${order.amount / 100}`

  return new Promise<CardCheckResult>((resolve, reject) => {
    let settled = false
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const rzp = new (window as any).Razorpay({
      key: order.key_id,
      order_id: order.order_id,
      amount: order.amount,
      currency: order.currency,
      name: 'ecalt',
      description: `Parent card check — ${amount}, refunded immediately`,
      prefill: { email: prefillEmail ?? '' },
      handler: async (response: RazorpayOrderResponse) => {
        settled = true
        try {
          const token = await getToken()
          if (!token) throw new CardCheckError('Session expired — please sign in again.')
          await confirmCardVerification(childUid, {
            razorpay_order_id: response.razorpay_order_id,
            razorpay_payment_id: response.razorpay_payment_id,
            razorpay_signature: response.razorpay_signature,
          }, token)
          resolve('verified')
        } catch (err) {
          reject(err)
        }
      },
      modal: { ondismiss: () => { if (!settled) resolve('cancelled') } },
    })
    rzp.open()
  })
}
