import { createContext, useContext, useEffect, useState } from 'react'

interface PaymentConfig {
  stripePublishableKey: string
  razorpayKeyId: string
  /** GST invoicing is on: INR prices are GST-inclusive. */
  gstEnabled: boolean
  /** 'razorpay': Razorpay takes every payment (USD outside India); 'auto': Razorpay in India, Stripe elsewhere. */
  paymentGateway: 'auto' | 'razorpay'
  loading: boolean
}

const PaymentConfigContext = createContext<PaymentConfig>({
  stripePublishableKey: '', razorpayKeyId: '', gstEnabled: false, paymentGateway: 'auto', loading: true,
})

export function PaymentConfigProvider({ children }: { children: React.ReactNode }) {
  const [config, setConfig] = useState<PaymentConfig>({
    stripePublishableKey: '', razorpayKeyId: '', gstEnabled: false, paymentGateway: 'auto', loading: true,
  })

  useEffect(() => {
    fetch('/api/v1/subscriptions/config')
      .then(r => r.json())
      .then(d => setConfig({
        stripePublishableKey: d.stripe_publishable_key ?? '',
        razorpayKeyId: d.razorpay_key_id ?? '',
        gstEnabled: d.gst_enabled === true,
        paymentGateway: d.payment_gateway === 'razorpay' ? 'razorpay' : 'auto',
        loading: false,
      }))
      .catch(() => setConfig(prev => ({ ...prev, loading: false })))
  }, [])

  return <PaymentConfigContext.Provider value={config}>{children}</PaymentConfigContext.Provider>
}

export const usePaymentConfig = () => useContext(PaymentConfigContext)
