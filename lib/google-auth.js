// Prefer a registered local desktop OAuth helper; retain the Brave-compatible
// HTTPS chromiumapp.org implicit flow as a fallback. Only access tokens enter
// extension session storage, never a client secret or refresh token.
export const GOOGLE_SCOPE = 'https://www.googleapis.com/auth/youtube.readonly';
export const NATIVE_HOST = 'org.gqgs.yt_recs_oauth';
export const TOKEN_KEY = 'yt-recs-google-access-token-session-v1';
const AUTH_URL = 'https://accounts.google.com/o/oauth2/v2/auth';
const EXPIRY_MARGIN_MS = 60_000;
// An interactive window left open indefinitely must not leave API Sync stuck.
export const AUTH_TIMEOUT_MS = 120_000;

export function configuredGoogleClientId(manifest) {
  const id = String(manifest?.oauth2?.client_id || '').trim();
  if (!/^[a-zA-Z0-9-]+\.apps\.googleusercontent\.com$/.test(id) ||
      id.includes('REPLACE_WITH')) return '';
  return id;
}

export function googleRedirectUrl(identity) {
  const url = new URL(identity.getRedirectURL('oauth2'));
  if (url.protocol !== 'https:' || !url.hostname.endsWith('.chromiumapp.org') ||
      url.pathname !== '/oauth2') {
    throw new Error('Unexpected extension OAuth redirect URL.');
  }
  return url.toString();
}

export function googleAuthorizationUrl({ clientId, redirectUrl, state, interactive }) {
  const url = new URL(AUTH_URL);
  url.searchParams.set('client_id', clientId);
  url.searchParams.set('redirect_uri', redirectUrl);
  url.searchParams.set('response_type', 'token');
  url.searchParams.set('scope', GOOGLE_SCOPE);
  url.searchParams.set('state', state);
  if (!interactive) url.searchParams.set('prompt', 'none');
  return url.toString();
}

export function parseGoogleRedirect(responseUrl, redirectUrl, state) {
  if (!responseUrl) throw new Error('Google did not return an OAuth redirect.');
  const expected = new URL(redirectUrl);
  const actual = new URL(responseUrl);
  if (actual.origin !== expected.origin || actual.pathname !== expected.pathname)
    throw new Error('OAuth redirect did not match the extension redirect URI.');
  const params = new URLSearchParams(actual.hash.slice(1));
  // Check state before accepting any returned token.
  if (params.get('state') !== state) throw new Error('OAuth state mismatch.');
  if (params.has('error')) {
    const reason = String(params.get('error')).slice(0, 90);
    throw new Error('Google OAuth: ' + reason);
  }
  const token = params.get('access_token');
  const seconds = Number(params.get('expires_in'));
  if (!token || params.get('token_type')?.toLowerCase() !== 'bearer' ||
      !Number.isFinite(seconds) || seconds <= 60 || seconds > 86400)
    throw new Error('Google returned an invalid or expired access token.');
  return { token, expiresInSeconds: seconds };
}

export function generateOAuthState(random = crypto.getRandomValues.bind(crypto)) {
  return [...random(new Uint8Array(24))].map(n => n.toString(16).padStart(2, '0')).join('');
}

export async function getGoogleAccessToken({
  interactive = false,
  identity = chrome.identity,
  sessionStorage = chrome.storage.session,
  manifest = chrome.runtime.getManifest(),
  now = Date.now,
  createState = generateOAuthState,
  authTimeoutMs = AUTH_TIMEOUT_MS,
  nativeRuntime = globalThis.chrome?.runtime
} = {}) {
  const clientId = configuredGoogleClientId(manifest);
  if (!clientId) throw new Error(
    'Configure the Web application OAuth client ID in manifest.json (see README).');
  if (!interactive) {
    const existing = (await sessionStorage.get(TOKEN_KEY))[TOKEN_KEY];
    if (existing?.clientId === clientId &&
        existing.expiresAt > now() + EXPIRY_MARGIN_MS &&
        typeof existing.token === 'string') return existing.token;
  }
  // Prefer the installed desktop helper. Only absence of the helper falls
  // back to the existing browser flow; revoked grants or keyring failures
  // must be surfaced rather than silently requesting another authorization.
  if (nativeRuntime?.sendNativeMessage) {
    let native;
    try {
      native = await nativeRuntime.sendNativeMessage(NATIVE_HOST, {
        action: 'get_token', interactive
      });
    } catch (error) {
      if (!/specified native messaging host not found|native messaging host not found|no such native application/i.test(String(error?.message || error)))
        throw new Error('Local YouTube OAuth helper is unavailable; check its installation.');
    }
    if (native) {
      if (!native.ok) throw new Error(String(native.error || 'Local YouTube authorization failed.').slice(0, 180));
      const seconds = Number(native.expiresInSeconds);
      if (typeof native.token !== 'string' || !native.token ||
          !Number.isFinite(seconds) || seconds <= 60 || seconds > 86400)
        throw new Error('Local helper returned an invalid access token.');
      await sessionStorage.set({ [TOKEN_KEY]: {
        token: native.token, clientId, expiresAt: now() + seconds * 1000
      } });
      return native.token;
    }
  }
  const redirectUrl = googleRedirectUrl(identity);
  const state = createState();
  if (!/^[a-zA-Z0-9_-]{24,128}$/.test(state)) throw new Error('Invalid OAuth state.');
  // Fallback authorization is interactive only on an explicit user action.
  const authPromise = identity.launchWebAuthFlow({
    url: googleAuthorizationUrl({ clientId, redirectUrl, state, interactive }),
    interactive,
    ...(!interactive ? { abortOnLoadForNonInteractive: false, timeoutMsForNonInteractive: 15_000 } : {})
  });
  let timeoutId;
  const timeout = new Promise((_, reject) => {
    timeoutId = setTimeout(() => reject(new Error(
      'Google authorization timed out. Check for an open Brave sign-in window, ' +
      'confirm the exact HTTPS redirect URI, and retry.'
    )), authTimeoutMs);
  });
  let responseUrl;
  try {
    responseUrl = await Promise.race([authPromise, timeout]);
  } finally {
    clearTimeout(timeoutId);
  }
  const response = parseGoogleRedirect(responseUrl, redirectUrl, state);
  // Ephemeral session storage survives MV3 worker restarts, but not browser
  // restarts. Never use chrome.storage.local or expose the token to content scripts.
  await sessionStorage.set({ [TOKEN_KEY]: {
    token: response.token, clientId,
    expiresAt: now() + response.expiresInSeconds * 1000
  } });
  return response.token;
}

export async function clearGoogleAccessToken(sessionStorage = chrome.storage.session,
  nativeRuntime = globalThis.chrome?.runtime) {
  await sessionStorage.remove(TOKEN_KEY);
  if (nativeRuntime?.sendNativeMessage) {
    let result;
    try {
      result = await nativeRuntime.sendNativeMessage(NATIVE_HOST, { action: 'forget' });
    } catch (error) {
      if (!/specified native messaging host not found|native messaging host not found|no such native application/i.test(String(error?.message || error))) throw new Error('Could not clear the local OAuth grant.');
    }
    if (result && !result.ok) throw new Error('Could not clear the local OAuth grant.');
  }
}
