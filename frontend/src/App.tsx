import { lazy, Suspense } from 'react'
import { BrowserRouter, Routes, Route, Navigate, useLocation } from 'react-router-dom'
import { HelmetProvider } from 'react-helmet-async'
import { Analytics } from '@vercel/analytics/react'
import { SpeedInsights } from '@vercel/speed-insights/react'
import { analyticsBeforeSend } from './lib/telemetryPrivacy'
import { ThemeProvider } from './lib/ThemeContext'
import { AuthProvider, useAuth } from './lib/AuthContext'
import { ToastProvider } from './lib/ToastContext'
import { SubscriptionProvider } from './lib/SubscriptionContext'
import { GeoProvider } from './lib/GeoContext'
import { PaymentConfigProvider } from './lib/PaymentConfig'
import { ImpersonationProvider } from './lib/ImpersonationContext'
import { ProfileProvider } from './lib/ProfileContext'
import { SchoolProvider } from './lib/SchoolContext'
import { KidModeGuard, KidModeNotice, StudentGuard, usePickerRedirect } from './components/family/ProfileRouting'
import OnboardingModal from './components/OnboardingModal'
import ImpersonationBanner from './components/ImpersonationBanner'
import ReconsentBanner from './components/ReconsentBanner'
import ErrorBoundary from './components/ErrorBoundary'
import BirthYearGate from './components/auth/BirthYearGate'
import IntentGate from './components/auth/IntentGate'
import { useProfiles } from './lib/ProfileContext'
import Under13Block from './components/auth/Under13Block'
import ParentalConsentForm, { ConsentSentScreen } from './components/auth/ParentalConsentForm'

const Home          = lazy(() => import('./pages/Home'))
const Learn         = lazy(() => import('./pages/Learn'))
const Pricing       = lazy(() => import('./pages/Pricing'))
const Admin         = lazy(() => import('./pages/Admin'))
const MindSignature = lazy(() => import('./pages/MindSignature'))
const Verify        = lazy(() => import('./pages/Verify'))
const Explore       = lazy(() => import('./pages/Explore'))
const Journeys      = lazy(() => import('./pages/Journeys'))
const Marketplace   = lazy(() => import('./pages/Marketplace'))
const Journey       = lazy(() => import('./pages/Journey'))
const Passport      = lazy(() => import('./pages/Passport'))
const Profile       = lazy(() => import('./pages/Profile'))
const ConsentConfirm = lazy(() => import('./pages/ConsentConfirm'))
const ConsentReport = lazy(() => import('./pages/ConsentReport'))
const Family        = lazy(() => import('./pages/Family'))
const Review        = lazy(() => import('./pages/Review'))
const FamilyChild   = lazy(() => import('./pages/FamilyChild'))
const Profiles      = lazy(() => import('./pages/Profiles'))
const Claim         = lazy(() => import('./pages/Claim'))
const Welcome       = lazy(() => import('./pages/Welcome'))
const ComingSoon    = lazy(() => import('./pages/ComingSoon'))
const PrivacyPolicy = lazy(() => import('./pages/PrivacyPolicy'))
const Terms         = lazy(() => import('./pages/Terms'))
const Parents       = lazy(() => import('./pages/Parents'))
const Contact       = lazy(() => import('./pages/Contact'))
const SchoolLayout    = lazy(() => import('./pages/school/SchoolLayout'))
const SchoolDashboard = lazy(() => import('./pages/school/SchoolDashboard'))
const SchoolStaff     = lazy(() => import('./pages/school/SchoolStaff'))
const SchoolSettings  = lazy(() => import('./pages/school/SchoolSettings'))
const SchoolUsage     = lazy(() => import('./pages/school/SchoolUsage'))
const SchoolStudents  = lazy(() => import('./pages/school/SchoolStudents'))
const SchoolClasses   = lazy(() => import('./pages/school/SchoolClasses'))
const SchoolClassDetail = lazy(() => import('./pages/school/SchoolClassDetail'))
const SchoolDocuments = lazy(() => import('./pages/school/SchoolDocuments'))
const SchoolCourses   = lazy(() => import('./pages/school/SchoolCourses'))
const SchoolCourseNew = lazy(() => import('./pages/school/SchoolCourseNew'))
const SchoolCourseBuilder = lazy(() => import('./pages/school/SchoolCourseBuilder'))
const LoginCardsPrint = lazy(() => import('./pages/school/LoginCardsPrint'))
const ClassSignIn     = lazy(() => import('./pages/ClassSignIn'))
const BadgeSignIn     = lazy(() => import('./pages/BadgeSignIn'))
const StudentHome     = lazy(() => import('./pages/StudentHome'))
const SchoolInviteAccept = lazy(() => import('./pages/SchoolInviteAccept'))

function PageSkeleton() {
  return (
    <div className="min-h-screen bg-[var(--bg-primary)] flex items-center justify-center">
      <div className="w-8 h-8 border-2 border-[var(--accent-primary)] border-t-transparent rounded-full animate-spin" />
    </div>
  )
}

function AppShell() {
  const { needsOnboarding, postSignInPhase, parentEmail, completeBirthYear, completeIntent, markConsentSent, dismissPostSignIn } = useAuth()
  const { pathname } = useLocation()
  const { needsPicker } = useProfiles()
  // The consent pages are parent-facing and often opened on the child's
  // device, where the child's session is active — the child's pending-consent
  // overlays must not cover them. The birth-year gate stays: a parent signing
  // in fresh on the consent page still needs their adult account established.
  const suppressChildGates = pathname.startsWith('/consent/')
  const pickerRedirect = usePickerRedirect()

  return (
    <>
      <Suspense fallback={<PageSkeleton />}>
        {pickerRedirect ?? <StudentGuard><KidModeGuard>
        <Routes>
          <Route path="/" element={<ErrorBoundary><Home /></ErrorBoundary>} />
          <Route path="/learn" element={<ErrorBoundary><Learn /></ErrorBoundary>} />
          <Route path="/pricing" element={<ErrorBoundary><Pricing /></ErrorBoundary>} />
          <Route path="/admin" element={<ErrorBoundary><Admin /></ErrorBoundary>} />
          <Route path="/mind-signature" element={<ErrorBoundary><MindSignature /></ErrorBoundary>} />
          <Route path="/verify/:hash" element={<ErrorBoundary><Verify /></ErrorBoundary>} />
          <Route path="/explore" element={<ErrorBoundary><Explore /></ErrorBoundary>} />
          <Route path="/journeys" element={<ErrorBoundary><Journeys /></ErrorBoundary>} />
          <Route path="/marketplace" element={<ErrorBoundary><Marketplace /></ErrorBoundary>} />
          <Route path="/journey/:id" element={<ErrorBoundary><Journey /></ErrorBoundary>} />
          <Route path="/passport" element={<ErrorBoundary><Passport /></ErrorBoundary>} />
          <Route path="/profile" element={<ErrorBoundary><Profile /></ErrorBoundary>} />
          <Route path="/privacy" element={<Navigate to="/profile" replace />} />
          <Route path="/privacy-policy" element={<ErrorBoundary><PrivacyPolicy /></ErrorBoundary>} />
          <Route path="/terms" element={<ErrorBoundary><Terms /></ErrorBoundary>} />
          <Route path="/parents" element={<ErrorBoundary><Parents /></ErrorBoundary>} />
          <Route path="/contact" element={<ErrorBoundary><Contact /></ErrorBoundary>} />
          <Route path="/welcome" element={<ErrorBoundary><Welcome /></ErrorBoundary>} />
          <Route path="/consent/confirm" element={<ErrorBoundary><ConsentConfirm /></ErrorBoundary>} />
          <Route path="/consent/report" element={<ErrorBoundary><ConsentReport /></ErrorBoundary>} />
          <Route path="/family" element={<ErrorBoundary><Family /></ErrorBoundary>} />
          <Route path="/review" element={<ErrorBoundary><Review /></ErrorBoundary>} />
          <Route path="/family/child/:uid" element={<ErrorBoundary><FamilyChild /></ErrorBoundary>} />
          <Route path="/profiles" element={<ErrorBoundary><Profiles /></ErrorBoundary>} />
          <Route path="/claim" element={<ErrorBoundary><Claim /></ErrorBoundary>} />
          {/* Schools (backend/plans/school-courses) — staff area + invite links */}
          <Route path="/school" element={<ErrorBoundary><SchoolLayout /></ErrorBoundary>}>
            <Route index element={<SchoolDashboard />} />
            <Route path="classes" element={<SchoolClasses />} />
            <Route path="classes/:classId" element={<SchoolClassDetail />} />
            <Route path="students" element={<SchoolStudents />} />
            <Route path="materials" element={<SchoolDocuments />} />
            <Route path="courses" element={<SchoolCourses />} />
            <Route path="courses/new" element={<SchoolCourseNew />} />
            <Route path="courses/:courseId" element={<SchoolCourseBuilder />} />
            <Route path="staff" element={<SchoolStaff />} />
            <Route path="usage" element={<SchoolUsage />} />
            <Route path="settings" element={<SchoolSettings />} />
          </Route>
          <Route path="/school/print/cards/:classId" element={<ErrorBoundary><LoginCardsPrint /></ErrorBoundary>} />
          <Route path="/school-invite" element={<ErrorBoundary><SchoolInviteAccept /></ErrorBoundary>} />
          {/* School students */}
          <Route path="/class" element={<ErrorBoundary><ClassSignIn /></ErrorBoundary>} />
          <Route path="/class/badge" element={<ErrorBoundary><BadgeSignIn /></ErrorBoundary>} />
          <Route path="/my-classes" element={<ErrorBoundary><StudentHome /></ErrorBoundary>} />
          {/* Child email/password logins were replaced by profiles on the parent's account. */}
          <Route path="/kids-login" element={<Navigate to="/" replace />} />
          <Route
            path="/sign-in"
            element={<ComingSoon title="Sign In — Coming Soon" description="User accounts are on the way. Drop your email and we'll notify you." />}
          />
          <Route
            path="/get-started"
            element={<ComingSoon title="Early Access" description="Join the waitlist and be among the first to unlock a personalized learning passport." />}
          />
          <Route
            path="*"
            element={<ComingSoon title="Page not found" description="This page doesn't exist yet — but your next learning journey is just one question away." />}
          />
        </Routes>
        </KidModeGuard></StudentGuard>}
      </Suspense>

      {/* Post-sign-in compliance gates — rendered in order of priority */}
      {postSignInPhase === 'birth_year' && (
        <BirthYearGate onSubmit={completeBirthYear} />
      )}
      {postSignInPhase === 'intent' && (
        <IntentGate onChoose={completeIntent} />
      )}
      {postSignInPhase === 'under_13' && (
        <Under13Block onDismiss={dismissPostSignIn} />
      )}
      {!suppressChildGates && postSignInPhase === 'consent_pending' && (
        <ParentalConsentForm onSent={markConsentSent} />
      )}
      {!suppressChildGates && postSignInPhase === 'consent_sent' && parentEmail && (
        <ConsentSentScreen parentEmail={parentEmail} onSignOut={dismissPostSignIn} />
      )}

      {/* Not over the "Who's learning?" picker: a parent's own interests are asked once
          they have opened their own profile (the account is then no longer waiting to pick). */}
      {needsOnboarding && !needsPicker && pathname !== '/profiles' && <OnboardingModal />}
      <ReconsentBanner />
      <KidModeNotice />
      <ImpersonationBanner />
    </>
  )
}

export default function App() {
  return (
    <HelmetProvider>
      <ThemeProvider>
        <AuthProvider>
          <ProfileProvider>
          <SchoolProvider>
          <ImpersonationProvider>
          <GeoProvider>
          <PaymentConfigProvider>
          <SubscriptionProvider>
          <ToastProvider>
            <BrowserRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
              <AppShell />
            </BrowserRouter>
          </ToastProvider>
          </SubscriptionProvider>
          </PaymentConfigProvider>
          </GeoProvider>
          </ImpersonationProvider>
          </SchoolProvider>
          </ProfileProvider>
        </AuthProvider>
        {/* No analytics on student sessions or student pages (compliance memo G5). */}
        <Analytics beforeSend={analyticsBeforeSend} />
        <SpeedInsights beforeSend={analyticsBeforeSend} />
      </ThemeProvider>
    </HelmetProvider>
  )
}
