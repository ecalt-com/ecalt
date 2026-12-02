// Module-level store for family profiles so non-React code (api.ts, raw
// fetches) can attach X-Profile-Id / X-Parent-Unlock without React context.
// Updated by ProfileContext. Contract: backend/plans/family-profiles/.

// Which profile is active is remembered per *launch*, not per device: the choice
// lives in sessionStorage, so a new tab or app window (and a fresh sign-in) opens
// the "Who's learning?" picker again, while a reload keeps the current profile.
//   sessionStorage  ecalt.activeProfile.<account>  this launch's choice
//   localStorage    ecalt.lastProfile.<account>    last used; only highlights a tile
//   localStorage    ecalt.deviceLock.<account>     a child uid the parent pinned to this
//                                                  device: launches go straight to it
// A profile chosen this launch wins over the device lock, so a parent who enters
// their PIN to switch away isn't bounced back on the next navigation.
const SESSION_KEY_PREFIX = 'ecalt.activeProfile.'
const LAST_KEY_PREFIX = 'ecalt.lastProfile.'
const LOCK_KEY_PREFIX = 'ecalt.deviceLock.'
const UNLOCK_KEY = 'ecalt.parentUnlock'

let _accountUid: string | null = null
let _activeProfileId: string | null = null
let _pinPrompt: (() => Promise<boolean>) | null = null

function safeGet(storage: Storage, key: string): string | null {
  try { return storage.getItem(key) } catch { return null }
}
function safeSet(storage: Storage, key: string, value: string | null) {
  try {
    if (value === null) storage.removeItem(key)
    else storage.setItem(key, value)
  } catch { /* private mode / blocked storage — in-memory state still works */ }
}

// Called once the signed-in account is known. Restores this launch's choice (or
// the device lock) for that account; null means show the picker.
export function setAccount(uid: string | null) {
  _accountUid = uid
  if (!uid) { _activeProfileId = null; return }
  // Before v2 the choice was kept in localStorage forever, so a device left in a
  // child's profile never showed the picker again. Drop it, but keep it as the
  // "last used" highlight. The parent tile still needs the PIN, so nothing here
  // gets weaker.
  const legacy = safeGet(localStorage, SESSION_KEY_PREFIX + uid)
  if (legacy !== null) {
    safeSet(localStorage, SESSION_KEY_PREFIX + uid, null)
    if (safeGet(localStorage, LAST_KEY_PREFIX + uid) === null) safeSet(localStorage, LAST_KEY_PREFIX + uid, legacy)
  }
  _activeProfileId = safeGet(sessionStorage, SESSION_KEY_PREFIX + uid) ?? safeGet(localStorage, LOCK_KEY_PREFIX + uid)
}

export function getAccountUid(): string | null {
  return _accountUid
}

// null = no choice made on this launch (show the picker).
export function getStoredProfileChoice(): string | null {
  return _activeProfileId
}

export function setActiveProfile(profileUid: string | null) {
  _activeProfileId = profileUid
  if (_accountUid) {
    safeSet(sessionStorage, SESSION_KEY_PREFIX + _accountUid, profileUid)
    if (profileUid) safeSet(localStorage, LAST_KEY_PREFIX + _accountUid, profileUid)
  }
  // Entering a child's profile must drop any parent unlock, or the child
  // inherits the parent's PIN session for its remaining minutes.
  if (isKidModeId(profileUid)) clearParentUnlock()
}

// Forget this launch's choice (sign-out), so the next sign-in shows the picker.
export function clearActiveProfileChoice() {
  if (_accountUid) safeSet(sessionStorage, SESSION_KEY_PREFIX + _accountUid, null)
  _activeProfileId = null
}

export function getLastProfile(): string | null {
  return _accountUid ? safeGet(localStorage, LAST_KEY_PREFIX + _accountUid) : null
}

// Device lock: "keep this device on <child>'s profile". null clears it.
export function getDeviceLock(): string | null {
  return _accountUid ? safeGet(localStorage, LOCK_KEY_PREFIX + _accountUid) : null
}

export function setDeviceLock(profileUid: string | null) {
  if (_accountUid) safeSet(localStorage, LOCK_KEY_PREFIX + _accountUid, profileUid)
}

function isKidModeId(profileUid: string | null): boolean {
  return !!profileUid && !!_accountUid && profileUid !== _accountUid
}

export function isKidMode(): boolean {
  return isKidModeId(_activeProfileId)
}

// The profile the request should act as, or null for the account itself.
export function getProfileHeaderValue(): string | null {
  return isKidMode() ? _activeProfileId : null
}

// ── Parent unlock (PIN) ──────────────────────────────────────────────────────
// Kept in sessionStorage (this tab only) so a Stripe redirect or reload within
// the 15-minute window doesn't ask for the PIN again.

export function setParentUnlock(token: string, expiresInSeconds: number) {
  const exp = Date.now() + expiresInSeconds * 1000 - 5_000
  safeSet(sessionStorage, UNLOCK_KEY, JSON.stringify({ token, exp, uid: _accountUid }))
}

export function clearParentUnlock() {
  safeSet(sessionStorage, UNLOCK_KEY, null)
}

export function getParentUnlock(): string | null {
  const raw = safeGet(sessionStorage, UNLOCK_KEY)
  if (!raw) return null
  try {
    const { token, exp, uid } = JSON.parse(raw) as { token: string; exp: number; uid: string | null }
    if (Date.now() >= exp || uid !== _accountUid) {
      clearParentUnlock()
      return null
    }
    return token
  } catch {
    clearParentUnlock()
    return null
  }
}

// ProfileContext registers a handler that opens the PIN modal; api.ts calls it
// when the backend answers 403 parent_unlock_required, then retries once.
export function registerPinPrompt(fn: (() => Promise<boolean>) | null) {
  _pinPrompt = fn
}

export function requestParentUnlock(): Promise<boolean> {
  return _pinPrompt ? _pinPrompt() : Promise.resolve(false)
}
