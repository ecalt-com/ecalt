import { createContext, useContext, useEffect, useRef, useState, useCallback } from 'react'
import {
  browserSessionPersistence,
  onAuthStateChanged,
  setPersistence,
  signInWithCustomToken,
  signInWithPopup,
  signOut as firebaseSignOut,
  getAdditionalUserInfo,
  type User,
} from 'firebase/auth'
import { firebaseAuth, googleProvider, microsoftProvider } from './firebase'
import { setStudentSession } from './telemetryPrivacy'
import { setOfflineScope } from './offline'
import { unregisterServiceWorkers } from './pwa'
import { clearActiveProfileChoice, clearParentUnlock, isKidMode as storeIsKidMode, setAccount as setProfileAccount } from './profileStore'
import { setSignupIntent } from './api'

// /claim is where a teen attaches their own Google login to an existing family
// profile — the new-account sign-up gates (birth year etc.) must not run there.
const onClaimPage = () => window.location.pathname.startsWith('/claim')

export type PostSignInPhase = 'none' | 'birth_year' | 'under_13' | 'consent_pending' | 'consent_sent' | 'intent'
export type UserRole = 'learner' | 'parent'
// 'school_student' accounts are created by their school (backend/plans/school-courses):
// no birth-year, consent or onboarding gates.
export type AccountKind = 'account' | 'profile' | 'school_student'

// School students' Firebase uids are minted by the backend as 'stu_…', so the
// kind is known the moment Firebase restores the session.
export const isStudentUid = (uid: string | null | undefined) => !!uid && uid.startsWith('stu_')

interface AuthContextValue {
  user: User | null
  loading: boolean
  needsOnboarding: boolean
  postSignInPhase: PostSignInPhase
  parentEmail: string | null
  role: UserRole | null
  accountKind: AccountKind | null
  signIn: (provider?: 'google' | 'microsoft') => Promise<void>
  // Class-code / badge sign-in: exchange the backend's custom token. Session
  // persistence — classroom devices are shared, closing the tab signs out.
  signInWithClassToken: (customToken: string) => Promise<void>
  signOut: () => Promise<void>
  getToken: () => Promise<string | null>
  refreshRole: () => Promise<void>
  dismissOnboarding: () => void
  requireOnboarding: () => void
  completeBirthYear: (birthYear: number, birthMonth?: number, country?: string) => Promise<void>
  submitParentalConsent: (parentEmail: string) => Promise<void>
  markConsentSent: (email: string) => void
  dismissPostSignIn: () => void
  // Answer "learning for myself" / "I'm a parent" (family profiles v2).
  completeIntent: (intent: 'self' | 'parent') => Promise<void>
}

const AuthContext = createContext<AuthContextValue>({
  user: null,
  loading: true,
  needsOnboarding: false,
  postSignInPhase: 'none',
  parentEmail: null,
  role: null,
  accountKind: null,
  signIn: async () => {},
  signInWithClassToken: async () => {},
  signOut: async () => {},
  getToken: async () => null,
  refreshRole: async () => {},
  dismissOnboarding: () => {},
  requireOnboarding: () => {},
  completeBirthYear: async () => {},
  submitParentalConsent: async () => {},
  markConsentSent: () => {},
  dismissPostSignIn: () => {},
  completeIntent: async () => {},
})

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<User | null>(firebaseAuth.currentUser)
  const [loading, setLoading] = useState(true)
  const [needsOnboarding, setNeedsOnboarding] = useState(false)
  const [postSignInPhase, setPostSignInPhase] = useState<PostSignInPhase>('none')
  const [parentEmail, setParentEmail] = useState<string | null>(null)
  const [role, setRole] = useState<UserRole | null>(null)
  const [accountKind, setAccountKind] = useState<AccountKind | null>(null)
  const [pendingBirthYear, setPendingBirthYear] = useState<number | null>(null)
  const [pendingBirthMonth, setPendingBirthMonth] = useState<number | null>(null)
  const [pendingCountry, setPendingCountry] = useState<string | null>(null)
  const userRef = useRef<User | null>(firebaseAuth.currentUser)
  const signingIn = useRef(false)
  const pendingUserRef = useRef<User | null>(null)
  // Tracks whether the initial auth state check (page load / refresh) has run.
  // Prevents the restore-session profile check from re-running on subsequent
  // auth changes triggered by signInWithPopup.
  const initialAuthCheckDone = useRef(false)

  // A pending teen who refreshes or re-logs in lands back on the parent-email
  // form; submitting it re-POSTs /users, whose teen branch requires birth_year
  // in the body. Recover it from the profile so the form still works.
  const enterConsentPending = (profile: { birth_year?: number | null; birth_month?: number | null }) => {
    if (profile.birth_year != null) setPendingBirthYear(profile.birth_year)
    if (profile.birth_month != null) setPendingBirthMonth(profile.birth_month)
    setPostSignInPhase('consent_pending')
  }

  // A new adult who hasn't finished onboarding is asked once whether they're
  // learning for themselves or setting up a child. Existing users (onboarding
  // done) and anyone already running a family are never asked.
  const needsIntent = (p: {
    account_kind?: string; signup_intent?: string | null; role?: string
    age_group_flag?: string | null; onboarding_done?: boolean
  }) =>
    (p.account_kind ?? 'account') === 'account' && p.signup_intent == null && p.role !== 'parent'
    && (p.age_group_flag ?? 'adult') === 'adult' && p.onboarding_done === false

  // Everything after the compliance gates: the intent question, then interests
  // onboarding. Never inside a child's profile, where the account's own
  // onboarding must not pop up in front of the child.
  const finishGates = (p: Parameters<typeof needsIntent>[0]) => {
    if (needsIntent(p) && !storeIsKidMode()) {
      setPostSignInPhase('intent')
    } else {
      setPostSignInPhase('none')
      if (p.onboarding_done === false && !storeIsKidMode()) setNeedsOnboarding(true)
    }
  }

  useEffect(() => {
    const unsub = onAuthStateChanged(firebaseAuth, async u => {
      // Before any state update, so the first requests children fire already
      // carry this device's chosen family profile.
      setProfileAccount(u?.uid ?? null)
      setStudentSession(isStudentUid(u?.uid))
      // Offline reading is per signed-in person and cleared at sign-out; school
      // students get neither it nor the service worker (shared classroom devices).
      setOfflineScope(isStudentUid(u?.uid) ? null : (u?.uid ?? null))
      if (isStudentUid(u?.uid)) void unregisterServiceWorkers()
      userRef.current = u
      setUser(u)
      setLoading(false)

      if (!u) {
        // Reset so the next page load re-checks the restored session.
        initialAuthCheckDone.current = false
        return
      }

      // On page load / refresh: a session was restored from IndexedDB but
      // postSignInPhase reset to 'none'. Re-check the backend so users who
      // never submitted their birth year can't bypass the gate with a refresh.
      if (!initialAuthCheckDone.current && !signingIn.current && onClaimPage()) {
        initialAuthCheckDone.current = true
      } else if (!initialAuthCheckDone.current && !signingIn.current) {
        initialAuthCheckDone.current = true
        try {
          const token = await u.getIdToken()
          const res = await fetch('/api/v1/users', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
            body: JSON.stringify({ email: u.email, display_name: u.displayName, photo_url: u.photoURL }),
          })
          if (res.ok) {
            const profile = await res.json()
            if (profile.role) setRole(profile.role)
            if (profile.account_kind) setAccountKind(profile.account_kind)
            if (profile.account_kind === 'school_student') return
            if (profile.needs_birth_year) {
              pendingUserRef.current = u
              setPostSignInPhase('birth_year')
            } else if (profile.account_status === 'parental_consent_pending') {
              enterConsentPending(profile)
            } else {
              finishGates(profile)
            }
          }
        } catch { /* non-critical */ }
      } else if (!initialAuthCheckDone.current) {
        // signIn() is in progress — it will handle all gate logic itself.
        initialAuthCheckDone.current = true
      }
    })
    return unsub
  }, [])

  const signIn = async (provider: 'google' | 'microsoft' = 'google') => {
    if (signingIn.current) return
    signingIn.current = true
    let result
    try {
      result = await signInWithPopup(firebaseAuth, provider === 'microsoft' ? microsoftProvider : googleProvider)
    } finally {
      signingIn.current = false
    }

    const isNewUser = getAdditionalUserInfo(result)?.isNewUser ?? false

    // The claim page links this login to an existing profile itself.
    if (onClaimPage()) return

    if (isNewUser) {
      // Intercept to collect birth year before creating the backend user record.
      pendingUserRef.current = result.user
      setPostSignInPhase('birth_year')
      return
    }

    // Returning user — upsert backend profile, then check if age verification is still needed.
    try {
      const token = await result.user.getIdToken()
      const res = await fetch('/api/v1/users', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
        body: JSON.stringify({
          email: result.user.email,
          display_name: result.user.displayName,
          photo_url: result.user.photoURL,
        }),
      })
      if (res.ok) {
        const profile = await res.json()
        if (profile.role) setRole(profile.role)
        if (profile.account_kind) setAccountKind(profile.account_kind)
        if (profile.needs_birth_year === true) {
          pendingUserRef.current = result.user
          setPostSignInPhase('birth_year')
          return
        }
        if (profile.account_status === 'parental_consent_pending') {
          enterConsentPending(profile)
          return
        }
        finishGates(profile)
      }
    } catch { /* non-critical */ }
  }

  const signInWithClassToken = async (customToken: string) => {
    await setPersistence(firebaseAuth, browserSessionPersistence)
    // onAuthStateChanged then runs the usual POST /users check, which returns
    // account_kind 'school_student' and skips every sign-up gate.
    await signInWithCustomToken(firebaseAuth, customToken)
    setAccountKind('school_student')
  }

  const completeBirthYear = async (birthYear: number, birthMonth?: number, country?: string) => {
    const u = pendingUserRef.current ?? userRef.current
    if (!u) return
    try {
      const token = await u.getIdToken()
      const res = await fetch('/api/v1/users', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
        body: JSON.stringify({
          email: u.email,
          display_name: u.displayName,
          photo_url: u.photoURL,
          birth_year: birthYear,
          ...(birthMonth ? { birth_month: birthMonth } : {}),
          ...(country ? { country } : {}),
        }),
      })
      if (res.status === 403) {
        const data = await res.json().catch(() => ({}))
        // detail is an object {error: "under_13", message: "..."}
        const err = data.detail?.error || data.error || ''
        if (err === 'under_13') {
          await firebaseSignOut(firebaseAuth)
          pendingUserRef.current = null
          setPostSignInPhase('under_13')
          return
        }
      }
      if (res.status === 400) {
        const data = await res.json().catch(() => ({}))
        if (data.detail?.error === 'parent_email_required') {
          // Teen flow: store birth details and advance to parent email collection.
          setPendingBirthYear(birthYear)
          setPendingBirthMonth(birthMonth ?? null)
          setPendingCountry(country ?? null)
          setPostSignInPhase('consent_pending')
          return
        }
      }
      if (res.ok) {
        const profile = await res.json()
        if (profile.role) setRole(profile.role)
        if (profile.account_kind) setAccountKind(profile.account_kind)
        pendingUserRef.current = null
        if (profile.account_status === 'parental_consent_pending') {
          setPendingBirthYear(birthYear)
          setPendingBirthMonth(birthMonth ?? null)
          setPendingCountry(country ?? null)
          setPostSignInPhase('consent_pending')
          return
        }
        finishGates(profile)
      }
    } catch { /* non-critical */ }
  }

  const completeIntent = async (intent: 'self' | 'parent') => {
    const u = userRef.current
    try {
      const token = u ? await u.getIdToken() : null
      if (token) await setSignupIntent(intent, token)
    } catch { /* never trap someone on this question; it is asked again next time */ }
    setPostSignInPhase('none')
    // A parent's own interests are asked when they first open their own profile.
    if (intent === 'self') setNeedsOnboarding(true)
  }

  const submitParentalConsent = async (email: string) => {
    const u = pendingUserRef.current ?? userRef.current
    if (!u || pendingBirthYear === null) throw new Error('Session expired. Please sign in again.')
    const token = await u.getIdToken()
    const res = await fetch('/api/v1/users', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
      body: JSON.stringify({
        email: u.email,
        display_name: u.displayName,
        photo_url: u.photoURL,
        birth_year: pendingBirthYear,
        ...(pendingBirthMonth ? { birth_month: pendingBirthMonth } : {}),
        ...(pendingCountry ? { country: pendingCountry } : {}),
        parent_email: email,
      }),
    })
    if (!res.ok) {
      const data = await res.json().catch(() => ({}))
      throw new Error(typeof data.detail === 'string' ? data.detail : 'Something went wrong. Try again.')
    }
    pendingUserRef.current = null
    setPendingBirthYear(null)
    setPendingBirthMonth(null)
    setPendingCountry(null)
    setParentEmail(email)
    setPostSignInPhase('consent_sent')
  }

  const markConsentSent = (email: string) => {
    setParentEmail(email)
    setPostSignInPhase('consent_sent')
  }

  const dismissPostSignIn = () => {
    setPostSignInPhase('none')
    pendingUserRef.current = null
    setParentEmail(null)
    setPendingBirthYear(null)
    setPendingBirthMonth(null)
    setPendingCountry(null)
  }

  const signOut = async () => {
    clearParentUnlock()
    // The next sign-in on this device starts at the "Who's learning?" picker.
    clearActiveProfileChoice()
    await firebaseSignOut(firebaseAuth)
    setNeedsOnboarding(false)
    setPostSignInPhase('none')
    pendingUserRef.current = null
    setParentEmail(null)
    setRole(null)
    setAccountKind(null)
    setPendingBirthYear(null)
    setPendingBirthMonth(null)
    setPendingCountry(null)
  }

  const getToken = useCallback(async (): Promise<string | null> => {
    const u = userRef.current
    if (!u) return null
    try {
      return await u.getIdToken()
    } catch {
      return null
    }
  }, [])

  // Role changes server-side mid-session (approving a consent request or
  // creating the first child promotes learner → parent). Callers that trigger
  // those actions refresh here so the Family nav link appears immediately.
  const refreshRole = useCallback(async (): Promise<void> => {
    const u = userRef.current
    if (!u) return
    try {
      const token = await u.getIdToken()
      const res = await fetch('/api/v1/users/me', { headers: { Authorization: `Bearer ${token}` } })
      if (res.ok) {
        const profile = await res.json()
        if (profile.role) setRole(profile.role)
      }
    } catch { /* non-critical */ }
  }, [])

  const dismissOnboarding = () => setNeedsOnboarding(false)
  const requireOnboarding = useCallback(() => setNeedsOnboarding(true), [])

  return (
    <AuthContext.Provider value={{
      user, loading, needsOnboarding, postSignInPhase, parentEmail, role, accountKind,
      signIn, signInWithClassToken, signOut, getToken, refreshRole,
      dismissOnboarding, requireOnboarding, completeBirthYear, submitParentalConsent, markConsentSent, dismissPostSignIn, completeIntent,
    }}>
      {children}
    </AuthContext.Provider>
  )
}

export const useAuth = () => useContext(AuthContext)
