from pathlib import Path
from typing import Optional

from pydantic_settings import BaseSettings

# Resolve .env relative to this file so the server can be started from any directory
_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    ANTHROPIC_API_KEY: str = ""
    OPENAI_API_KEY: str = ""
    ALLOWED_ORIGINS: str = "http://localhost:3000"
    ENVIRONMENT: str = "development"
    FIREBASE_PROJECT_ID: str = ""
    # Service-account JSON (full key file contents) for Firebase Admin REST calls —
    # needed to purge under-13 Firebase Auth records created before the age gate
    # and the logins of deleted accounts.
    FIREBASE_SERVICE_ACCOUNT_JSON: str = ""
    # Under-13 family profiles stay off until card verification is tested end to
    # end (plans/family-profiles Phase 4); 13+ profiles can be created regardless.
    ENABLE_MANAGED_CHILDREN: bool = False
    MAX_CHILDREN_PER_PARENT: int = 5
    # Stripe card verification of the parent (under-13s everywhere, minors in India).
    # Set false (Railway env) ONLY while testing: the Stripe step is skipped for
    # everyone. Profiles created meanwhile keep the card tier and are marked
    # waived; when this is switched back on (at launch) they are restricted until
    # a parent verifies (EVE G-01, plans/eve-visual-engine/adr/0001).
    CARD_VERIFICATION_REQUIRED: bool = True
    # Restricted waived profiles are deleted after this many days restricted, only
    # when RESTRICTED_PROFILE_EXPIRY_ENABLED is true; until then the nightly job logs them.
    RESTRICTED_PROFILE_EXPIRY_DAYS: int = 14
    RESTRICTED_PROFILE_EXPIRY_ENABLED: bool = False
    # Supabase Storage — hero images bucket. Service-role key is required for
    # uploads (bypasses RLS); leave empty to disable image generation entirely.
    SUPABASE_URL: str = ""
    SUPABASE_SERVICE_ROLE_KEY: str = ""

    # Postgres — prefer DATABASE_URL (Supabase pooler); fallback to individual params
    DATABASE_URL: str = ""
    # Connections per process, and how long a request waits for a free one
    # before answering 503 server_busy (SC-802: a class signing in at once).
    DB_POOL_MAX: int = 20
    DB_POOL_WAIT_SECONDS: float = 10.0
    DB_HOST: str = ""
    DB_PORT: int = 5432
    DB_NAME: str = "postgres"
    DB_USER: str = "postgres"
    DB_PASSWORD: str = ""

    SENTRY_DSN: str = ""
    LOG_LEVEL: str = "INFO"
    STRIPE_SECRET_KEY: str = ""
    STRIPE_WEBHOOK_SECRET: str = ""
    STRIPE_PUBLISHABLE_KEY: str = ""
    FRONTEND_URL: str = "http://localhost:3000"

    GEO_DEFAULT_COUNTRY: str = "IN"

    RAZORPAY_KEY_ID: str = ""
    RAZORPAY_KEY_SECRET: str = ""
    RAZORPAY_WEBHOOK_SECRET: str = ""
    # "auto": Razorpay in India (INR), Stripe elsewhere (USD).
    # "razorpay": Razorpay for everyone; outside India in USD (needs Razorpay
    # international payments approved). Stripe is then unused, including for the
    # parental card check. plans/global-payments/README.md (decision D1b).
    PAYMENT_GATEWAY: str = "auto"
    # Parental card check on Razorpay: a tiny charge refunded at once.
    CARD_CHECK_AMOUNT_INR_PAISE: int = 100   # INR 1
    CARD_CHECK_AMOUNT_USD_CENTS: int = 100   # USD 1

    # GST tax invoices (plans/global-payments/tax.md). Off until ECALT's GSTIN
    # is configured; an invalid GSTIN keeps it off (logged at startup).
    GST_ENABLED: bool = False
    GST_GSTIN: str = ""                 # 15 chars; first two digits = state code
    GST_LEGAL_NAME: str = ""
    GST_TRADE_NAME: str = "ECALT"
    GST_ADDRESS: str = ""               # registered address, printed on invoices
    GST_LUT_ARN: str = ""               # LUT reference; empty = exports charge IGST
    GST_SAC_CODE: str = "999293"        # VERIFY with the CA
    GST_RATE_BP: int = 1800             # 18%
    GST_EFFECTIVE_FROM: str = ""        # ISO date; no invoices for payments before it
    GST_INVOICE_PREFIX: str = "INV"
    GST_CREDIT_NOTE_PREFIX: str = "CN"

    # Notification channels — Brevo HTTP API (preferred) or SMTP fallback
    BREVO_API_KEY: str = ""
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_LOGIN: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM_EMAIL: str = "noreply@ecalt.app"
    TWILIO_ACCOUNT_SID: str = ""
    TWILIO_AUTH_TOKEN: str = ""
    TWILIO_WHATSAPP_FROM: str = "whatsapp:+14155238886"
    NOTIFICATION_SIGNING_SECRET: str = ""
    # Set to false to disable a channel globally (overrides per-user prefs)
    NOTIFICATIONS_EMAIL_ENABLED: bool = True
    NOTIFICATIONS_WHATSAPP_ENABLED: bool = True
    # Exactly ONE instance may run the notification scheduler. A second
    # instance (e.g. local dev against the shared DB) races the daily-cap
    # check and double-sends — keep this false everywhere but production.
    # Cross-worker cache invalidation (core/cache_bus.py). None = on when WEB_CONCURRENCY > 1.
    CACHE_BUS_ENABLED: Optional[bool] = None
    # Shared rate-limit counters across workers, e.g. redis://… (None = per-process memory).
    RATE_LIMIT_STORAGE_URI: Optional[str] = None
    # Step completion for ordinary journeys: 'required' = pass the step quiz (or skip it with
    # confirmation); 'optional' = 'Mark as read' completes a step and the quiz is practice, with
    # the step added to the spaced-review queue either way. School courses follow their class setting.
    QUIZ_GATE_MODE: str = "required"
    SCHEDULER_ENABLED: bool = True

    # Visual Intelligence Layer — off by default. Planning without any
    # renderer to route to just spends tokens for no learner-visible
    # benefit, so this stays false until Phase 2 (renderers) lands and the
    # orchestrator is actually wired into step-content generation.
    VISUAL_INTELLIGENCE_ENABLED: bool = False
    VISUAL_NATIVE_RENDER_ENABLED: bool = False
    VISUAL_RETRIEVAL_ENABLED: bool = False
    VISUAL_IMAGE_GENERATION_ENABLED: bool = False
    # One text-free AI picture per lesson step (step_illustration_service). Also
    # needs VISUAL_IMAGE_GENERATION_ENABLED; set false to stop them without a deploy.
    STEP_ILLUSTRATIONS_ENABLED: bool = True
    VISUAL_VIDEO_GENERATION_ENABLED: bool = False
    VISUAL_TELEMETRY_ENABLED: bool = False

    # EVE cost governor (plans/eve-visual-engine, Phase 1). Off: no ledger
    # reads or writes, no caps, no kill switches — spending behaves exactly as
    # before. Needs migration 027_eve_cost_governor.sql before turning on.
    EVE_COST_GOVERNOR_ENABLED: bool = False
    # EVE QA gates (Phase 2). Off: no QA calls and no serving gate; visuals
    # behave exactly as before. Needs migration 028_eve_qa.sql.
    EVE_QA_ENABLED: bool = False
    # EVE Phase 3 routing (plans/eve-visual-engine): brief dedup and in-flight
    # claims, learner T2 quotas. Needs migration 029.
    EVE_ROUTING_ENABLED: bool = False
    # Reuse our own images by brief similarity. Needs 029 with pgvector.
    EVE_OWN_ASSET_SEARCH_ENABLED: bool = False
    # EVE Phase 4 templates (equation_reveal, plot, number_line, ...). Turn on
    # only once the frontend renderers ship (plans/eve-visual-engine/frontend-changes.md).
    EVE_TEMPLATES_V2_ENABLED: bool = False
    # EVE Phase 5 freshness layer: nightly source checks, fact_deps, targeted
    # invalidation of visuals whose facts changed. Needs migration 030.
    EVE_FRESHNESS_ENABLED: bool = False
    # EVE Phase 5 atoms (analogies, misconceptions, question pool), pilot
    # topics only. Needs migration 030.
    EVE_ATOMS_ENABLED: bool = False
    # EVE Phase 6 Track B (reach content). Off: no trend ingestion, no packs.
    # Posting additionally needs ENVIRONMENT=production, EVE_TRACK_B_DRY_RUN=false,
    # the platform in EVE_TRACK_B_PLATFORMS and its credentials. Needs migration 031.
    EVE_TRACK_B_ENABLED: bool = False
    EVE_TRACK_B_DRY_RUN: bool = True
    EVE_TRACK_B_PLATFORMS: str = ""          # e.g. "telegram,linkedin,facebook"
    EVE_TRACK_B_REGION: str = "IN"           # YouTube trending region
    YOUTUBE_API_KEY: str = ""
    TELEGRAM_BOT_TOKEN: str = ""
    TELEGRAM_CHANNEL_ID: str = ""            # @channelname or -100... id
    LINKEDIN_ACCESS_TOKEN: str = ""
    LINKEDIN_ORG_URN: str = ""               # urn:li:organization:123
    FACEBOOK_PAGE_ID: str = ""
    FACEBOOK_PAGE_TOKEN: str = ""

    # Schools (plans/school-courses). Off: every /schools, /school-invites,
    # /school-login and /admin/schools route returns 404. Turning it on creates nothing — schools
    # only exist once an ECALT admin creates one.
    SCHOOLS_ENABLED: bool = False
    # Version of the school data processing agreement shown to school owners;
    # bump it when the DPA text changes so owners must accept again.
    SCHOOL_DPA_VERSION: str = "2026-10"
    SCHOOL_INVITE_TTL_DAYS: int = 7
    # Student sessions (class-code / picture / PIN / badge sign-in) end this
    # long after the sign-in, whatever Firebase's token refresh does — shared
    # classroom devices.
    SCHOOL_STUDENT_SESSION_HOURS: int = 12
    # Flood backstops on the public student sign-in endpoints (per client IP).
    # The real brute-force defence is keyed on the student/class (DB throttles);
    # these only cap pathological request floods. Sized generously for a
    # classroom burst at the bell. NB (SC-009): behind Railway's proxy the
    # limiter may see the proxy IP, making these effectively shared — tune up or
    # resolve the proxy-IP keying before a large deployment.
    # Trust Vercel's x-vercel-forwarded-for when the request carries its proxy
    # signature (SPA calls via the /api rewrite). See core/limiter.py.
    RATE_LIMIT_TRUST_VERCEL_HEADER: bool = True
    SCHOOL_SIGNIN_RATELIMIT: str = "240/minute"
    SCHOOL_BADGE_RATELIMIT: str = "120/minute"
    # Days to keep high-volume 'student.sign_in_failed' audit rows (the class
    # throttle only needs the last few minutes). Other audit events are kept.
    SCHOOL_SIGNIN_FAIL_RETENTION_DAYS: int = 30
    # Days a terminated school's data is kept (for export) before the nightly
    # offboarding job deletes it (SC-803, DPA §9.2).
    SCHOOL_OFFBOARDING_GRACE_DAYS: int = 30

    # ── Document ingestion + course builder (M3/M4, README §3.6–3.14) ──────────
    # The in-process background-job worker (document extraction, course
    # generation). Independent of SCHEDULER_ENABLED so dev can process jobs, but
    # like the scheduler it must point at the right DB — keep it OFF locally
    # unless pointed at a local DB. Turn on for Railway dev + prod.
    SCHOOL_JOBS_WORKER_ENABLED: bool = False
    # Global cap on jobs running at once across the process, plus a per-school
    # cap so one school can't starve the queue.
    SCHOOL_JOBS_MAX_CONCURRENCY: int = 4
    SCHOOL_JOBS_PER_SCHOOL_CONCURRENCY: int = 2
    # A 'running' job whose lock is older than this is assumed dead (lost to a
    # redeploy) and re-queued.
    SCHOOL_JOBS_STALE_LOCK_MINUTES: int = 10
    # Seconds the worker sleeps when the queue is empty before polling again.
    SCHOOL_JOBS_POLL_SECONDS: float = 5.0
    # Parallel step-content builds inside a single build job.
    SCHOOL_GENERATION_CONCURRENCY: int = 4
    # Uploaded source material: size, page and character caps.
    SCHOOL_DOC_MAX_MB: int = 25
    SCHOOL_DOC_MAX_PAGES: int = 300
    SCHOOL_DOC_MAX_CHARS: int = 400_000
    # OCR for scanned/garbled documents (M3b). Off in v1 — such documents are
    # detected and marked needs_ocr instead.
    SCHOOL_DOC_OCR_ENABLED: bool = False
    # Private Supabase Storage bucket holding uploaded originals. Needs
    # SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY; document endpoints return 503
    # without them.
    SCHOOL_MATERIALS_BUCKET: str = "school-materials"
    # Wall-clock and memory caps for the sandboxed extraction subprocess, so a
    # hostile document can't hang or OOM the worker.
    SCHOOL_DOC_EXTRACT_TIMEOUT_SECONDS: int = 120
    SCHOOL_DOC_EXTRACT_MEMORY_MB: int = 1024

    @property
    def allowed_origins(self) -> list[str]:
        return [o.strip() for o in self.ALLOWED_ORIGINS.split(",") if o.strip()]

    model_config = {"env_file": str(_ENV_FILE), "env_file_encoding": "utf-8"}


settings = Settings()
