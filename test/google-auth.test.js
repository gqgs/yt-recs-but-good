import test from 'node:test';
import assert from 'node:assert/strict';
import {
  GOOGLE_SCOPE, TOKEN_KEY, googleAuthorizationUrl, googleRedirectUrl,
  configuredGoogleClientId, parseGoogleRedirect, getGoogleAccessToken
} from '../lib/google-auth.js';

const clientId = '123456789-abc.apps.googleusercontent.com';
const manifest = { oauth2: { client_id: clientId } };
const redirect = 'https://abcdefghijklmnop.chromiumapp.org/oauth2';
const NOW = 1000000000000;
const state = 'an-auth-state-that-is-long-enough';
const store = {};
const sessionStorage = {
  async get(k) { return { [k]: store[k] }; },
  async set(v) { Object.assign(store, v); },
  async remove(k) { delete store[k]; }
};
function identity({ error = null } = {}) {
  return {
    calls: [],
    getRedirectURL(path) { assert.equal(path, 'oauth2'); return redirect; },
    async launchWebAuthFlow({ url, interactive }) {
      this.calls.push({ url, interactive });
      const auth = new URL(url);
      const returnedState = auth.searchParams.get('state');
      return redirect + '#' + new URLSearchParams({
        ...(error ? { error } : { access_token: 'test-access-token', token_type: 'Bearer', expires_in: '3600' }),
        state: returnedState
      });
    }
  };
}
test('requires configured Google client without accepting placeholders', () => {
  assert.equal(configuredGoogleClientId(manifest), clientId);
  assert.equal(configuredGoogleClientId({ oauth2: { client_id: 'REPLACE_WITH_WEB_CLIENT_ID.apps.googleusercontent.com' } }), '');
});
test('authorization is HTTPS, scope-limited, and silent unless initiated by user', () => {
  const silent = new URL(googleAuthorizationUrl({ clientId, redirectUrl: redirect, state, interactive: false }));
  assert.equal(silent.origin, 'https://accounts.google.com');
  assert.equal(silent.searchParams.get('redirect_uri'), redirect);
  assert.equal(silent.searchParams.get('response_type'), 'token');
  assert.equal(silent.searchParams.get('scope'), GOOGLE_SCOPE);
  assert.equal(silent.searchParams.get('prompt'), 'none');
  assert.equal(silent.searchParams.get('state'), state);
  const manual = new URL(googleAuthorizationUrl({ clientId, redirectUrl: redirect, state, interactive: true }));
  assert.equal(manual.searchParams.has('prompt'), false);
});
test('rejects an unexpected redirect, state mismatch, or missing bearer token', () => {
  const valid = redirect + '#access_token=x&token_type=Bearer&expires_in=3600&state=' + state;
  assert.equal(parseGoogleRedirect(valid, redirect, state).token, 'x');
  assert.throws(() => parseGoogleRedirect('https://attacker.example/oauth2#access_token=x&state=' + state, redirect, state), /redirect/);
  assert.throws(() => parseGoogleRedirect(valid, redirect, 'incorrect-state'), /state mismatch/);
  assert.throws(() => parseGoogleRedirect(redirect + '#state=' + state, redirect, state), /invalid or expired/);
  assert.throws(() => parseGoogleRedirect(redirect + '#error=access_denied&state=' + state, redirect, state), /access_denied/);
});
test('uses session cache, reauthenticates silently when expired and never logs tokens', async () => {
  const id = identity();
  const args = { identity: id, sessionStorage, manifest, now: () => NOW, createState: () => state };
  const token = await getGoogleAccessToken({ ...args, interactive: true });
  assert.equal(token, 'test-access-token');
  assert.equal(store[TOKEN_KEY].token, token);
  assert.equal(store[TOKEN_KEY].expiresAt, NOW + 3600000);
  assert.equal(await getGoogleAccessToken({ ...args, interactive: false }), token);
  assert.equal(id.calls.length, 1);
  assert.equal(await getGoogleAccessToken({ ...args, interactive: false, now: () => NOW + 3700000 }), token);
  assert.equal(id.calls.length, 2);
  assert.equal(id.calls[1].interactive, false);
  assert.ok(!id.calls[1].url.includes('test-access-token'));
});
test('rejects malformed redirect generators', () => {
  assert.throws(() => googleRedirectUrl({ getRedirectURL: () => 'http://localhost:5555' }), /Unexpected/);
});

test('stalled interactive Brave authorization times out without caching credentials', async () => {
  const pending = {
    getRedirectURL() { return redirect; },
    launchWebAuthFlow() { return new Promise(() => {}); }
  };
  const scratch = {};
  const ephemeral = {
    async get(k) { return { [k]: scratch[k] }; },
    async set(v) { Object.assign(scratch, v); },
    async remove(k) { delete scratch[k]; }
  };
  await assert.rejects(getGoogleAccessToken({
    identity: pending, manifest, sessionStorage: ephemeral,
    createState: () => state, interactive: true,
    authTimeoutMs: 12
  }), /authorization timed out/i);
  assert.deepEqual(scratch, {});
});

test('native helper renews access and caches only a short-lived access token', async () => {
  const cache = {};
  const storage = {
    async get(k) { return { [k]: cache[k] }; },
    async set(v) { Object.assign(cache, v); }
  };
  const calls = [];
  const nativeRuntime = {
    async sendNativeMessage(host, message) {
      calls.push({ host, message });
      return { ok: true, token: 'synthetic-access-' + calls.length, expiresInSeconds: 3600 };
    }
  };
  const id = identity();
  const args = { identity: id, sessionStorage: storage, manifest, nativeRuntime, now: () => NOW };
  assert.equal(await getGoogleAccessToken({ ...args, interactive: true }), 'synthetic-access-1');
  assert.equal(await getGoogleAccessToken(args), 'synthetic-access-1');
  assert.equal(await getGoogleAccessToken({ ...args, now: () => NOW + 3700000 }), 'synthetic-access-2');
  assert.equal(id.calls.length, 0);
  assert.deepEqual(calls.map(c => c.message), [
    { action: 'get_token', interactive: true }, { action: 'get_token', interactive: false }
  ]);
  assert.equal(cache[TOKEN_KEY].expiresAt, NOW + 3700000 + 3600000);
  assert.equal(Object.keys(cache[TOKEN_KEY]).sort().join(','), 'clientId,expiresAt,token');
});

test('missing native host uses legacy Brave flow; explicit native grant errors never trigger fallback', async () => {
  const storage = { async get() { return {}; }, async set() {} };
  const id = identity();
  const args = { identity: id, manifest, sessionStorage: storage, createState: () => state };
  const absent = { async sendNativeMessage() { throw new Error('Specified native messaging host not found.'); } };
  assert.equal(await getGoogleAccessToken({ ...args, nativeRuntime: absent, interactive: true }), 'test-access-token');
  assert.equal(id.calls.length, 1);
  const revoked = { async sendNativeMessage() { return { ok: false, code: 'needs_auth', error: 'Google authorization expired or was revoked; authorize again.' }; } };
  await assert.rejects(getGoogleAccessToken({ ...args, nativeRuntime: revoked }), /revoked/);
  assert.equal(id.calls.length, 1);
});
