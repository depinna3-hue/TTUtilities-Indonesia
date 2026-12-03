#!/usr/bin/env -S deno run --allow-all
// yt-daemon.mjs — DAEMON PERSISTEN helper YouTube untuk Nadia (TTUtilities).
//
// Turunan yt-daemon.mjs bot Rust "TeamTalk Musik" (sesi dibuat sekali,
// dipakai ulang — jauh lebih cepat daripada spawn proses baru tiap lagu).
// Bedanya dari versi Rust: jawaban stream menyertakan judul/artis/durasi
// (tambahan Nadia di findStream/cmdStreamSidecar/cmdStreamDaemon) supaya
// player.py bisa mengisi info dict tanpa yt-dlp.
//
// Dipanggil bot Rust sebagai subprocess: `deno run --allow-all
// yt-deno.mjs --cookies <path> <perintah> [arg...]` (lihat EMONBOT_NODE
// + EMONBOT_NODE_ARGS di search.rs). Interface JSON: SATU objek JSON ke
// stdout, semua log ke stderr, argumen --cookies.
//
// Perintah: search-song, search-video, stream, player, radio, top-hits.
// Env: YT_COOKIES, YT_NO_PO, YT_DEBUG, YT_PO_BINDING, YT_PO_SESSION
// (sama seperti yt.mjs).
//
// Dependensi via npm: specifier (Deno mengunduh + cache dari npm).
// VERSI SAMA DENGAN MEDIASTREAMER (Fauzan) — dicek dari strings binary:
// youtubei.js 18.0.0, bgutils-js 3.2.0, jsdom 25.0.1.
//
// PERINTAH stream MENIRU SIDECAR FAUZAN (MediaStreamer, diekstrak dari
// binary, ~/workspace/mediastreamer-extracted/sidecar.ts — TERBUKTI dapat
// URL stream dari VM yang sama tempat helper lama 0 URL). Akar masalah
// lama: helper pakai klien WEB untuk stream → YouTube mengembalikan
// format kosong dari IP datacenter; Fauzan TIDAK PERNAH pakai WEB untuk
// stream — loop fallback klien signed-in MWEB → WEB_CREATOR → YTMUSIC,
// lalu anonim VISIONOS → TV_SIMPLY → YTMUSIC, token per klien,
// getBasicInfo, m4a itag 140 original, selalu decipher + shim eval,
// bootstrap SAPISIDHASH lengkap, minter BG.Challenge.create, probe URL.
// JANGAN publikasikan sidecar (izin Fauzan hanya bot pribadi Emon).
import { Innertube, Platform, UniversalCache } from 'npm:youtubei.js@18.0.0';
import { BG, USER_AGENT, getHeaders, buildURL, base64ToU8, u8ToBase64 } from 'npm:bgutils-js@3.2.0';
import { JSDOM } from 'npm:jsdom@25.0.1';
import fs from 'node:fs';

// Required (cara Fauzan): tanpa evaluator, decipher selalu gagal
// ("you must provide your own JavaScript evaluator").
// deno-lint-ignore require-await
Platform.shim.eval = async (data) => new Function(data.output)();

// youtubei.js menulis log ke stdout; stdout hanya boleh berisi jawaban.
console.log = console.info = console.debug = console.error;

/** Tulis SATU objek JSON jawaban ke stdout (satu-satunya yang dibaca Rust). */
function answer(obj) {
  process.stdout.write(`${JSON.stringify(obj)}\n`);
}

// Request key WAA YouTube (dipakai discord-player-youtubei untuk
// GenerateIT; nilai ini publik di implementasi mereka).
const WAA_REQUEST_KEY = 'O43z0dpjhgX20SCx4KAo';
const DEBUG = process.env.YT_DEBUG === '1';

function log(...args) {
  if (DEBUG) console.error('[yt]', ...args);
}
function warn(...args) {
  console.error('[yt] peringatan:', ...args);
}

// User-Agent browser tetap (bukan "node") — fetch Node tanpa UA dikenali
// sebagai bot dan koneksinya bisa ditutup YouTube dari IP datacenter.
const BROWSER_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36';
const FETCH_TIMEOUT_MS = 30000;

// Rangkai pesan error lengkap dengan rantai penyebab. Undici menyembunyikan
// akar masalah di `cause` (DNS / ECONNREFUSED / TLS / socket hang up),
// sedangkan `e.message` cuma "fetch failed" — tidak ada gunanya.
function errorDetail(e) {
  const parts = [];
  const seen = new Set();
  let cur = e;
  while (cur && typeof cur === 'object' && !seen.has(cur)) {
    seen.add(cur);
    const name = cur.name ? `${cur.name}: ` : '';
    const msg = cur.message || String(cur);
    const code = cur.code ? ` [code=${cur.code}]` : '';
    parts.push(`${name}${msg}${code}`);
    cur = cur.cause;
  }
  if (!parts.length) return String(e);
  return parts.join(' <- disebabkan oleh: ');
}

// Fetch dengan header browser + timeout + log detail saat gagal.
// Dipakai untuk SEMUA request YouTube (bootstrap, session, API, PO Token)
// supaya tidak ada request yang keluar dengan "User-Agent: node".
async function browserFetch(url, init = {}) {
  const headers = new Headers(init.headers || {});
  if (!headers.has('user-agent')) headers.set('user-agent', BROWSER_UA);
  if (!headers.has('accept-language')) headers.set('accept-language', 'id-ID,id;q=0.9,en;q=0.8');
  if (!headers.has('accept')) headers.set('accept', '*/*');
  const signal = init.signal || AbortSignal.timeout(FETCH_TIMEOUT_MS);
  try {
    return await fetch(url, { ...init, headers, signal });
  } catch (e) {
    console.error('[yt] fetch gagal:', String(url).slice(0, 120), '->', errorDetail(e));
    throw e;
  }
}

// Baca konteks InnerTube akun dari homepage YouTube yang sudah login
// (cara MediaStreamer: "account bootstrap"). Mengembalikan
// { visitorData, clientVersion, apiKey } atau null kalau gagal.
// Dipakai supaya Innertube.create bisa jalan lokal tanpa fetch sw.js_data.
async function bootstrapSession(cookieHeader) {
  try {
    const res = await browserFetch('https://www.youtube.com/', {
      headers: { cookie: cookieHeader, referer: 'https://www.youtube.com/' },
    });
    if (!res.ok) {
      warn('bootstrap homepage HTTP', res.status, '— lanjut tanpa bootstrap.');
      return null;
    }
    const html = await res.text();
    const visitor = html.match(/"visitorData":"([A-Za-z0-9%_\-]+)"/);
    const version = html.match(/"clientVersion":"([\d.]+)"/);
    const apiKey = html.match(/"INNERTUBE_API_KEY":"([^"]+)"/);
    if (!visitor) {
      warn('bootstrap: visitorData tidak ditemukan di homepage — lanjut tanpa bootstrap.');
      return null;
    }
    log('bootstrap ok, clientVersion=', version ? version[1] : '?');
    return {
      visitorData: visitor[1],
      clientVersion: version ? version[1] : '',
      apiKey: apiKey ? apiKey[1] : '',
    };
  } catch (e) {
    warn('bootstrap homepage gagal:', errorDetail(e), '— lanjut tanpa bootstrap.');
    return null;
  }
}

// ---------------------------------------------------------------- cookies
// Parse file cookies Netscape -> { header, visitorData }.
// Hanya path "/" + nama duplikat diambil satu (pertama menang).
// Domain .youtube.com didahulukan supaya nilai sesi YouTube yang dipakai.
function parseCookies(contents) {
  const byName = new Map();
  let visitorData = '';
  for (const raw of contents.split('\n')) {
    const line = raw.startsWith('#HttpOnly_') ? raw.slice('#HttpOnly_'.length) : raw;
    if (!line || line.startsWith('#')) continue;
    const cols = line.split('\t');
    if (cols.length < 7) continue;
    const domain = cols[0].trim();
    if (cols[2].trim() !== '/') continue; // hanya path root
    const name = cols[5].trim();
    const value = cols[6].trim();
    if (!name || !value) continue;
    if (name === 'VISITOR_INFO1_LIVE' && !visitorData) visitorData = value;
    // .youtube.com menang atas .google.com (file diurutkan begitu);
    // nama yang sudah ada dari .youtube.com tidak ditimpa .google.com.
    if (byName.has(name)) {
      const prev = byName.get(name);
      if (prev.domain === '.google.com' && domain === '.youtube.com') {
        byName.set(name, { value, domain });
      }
      continue;
    }
    byName.set(name, { value, domain });
  }
  const header = [...byName.entries()].map(([n, v]) => `${n}=${v.value}`).join('; ');
  return { header, visitorData };
}

// ================================================================
// JALUR STREAM ALA SIDECAR FAUZAN (diadaptasi dari
// ~/workspace/mediastreamer-extracted/sidecar.ts — JANGAN publikasikan).
// ================================================================

// Login cookies; the rest of a browser export is not needed.
const WANTED_COOKIES = new Set([
  'SID', 'HSID', 'SSID', 'APISID', 'SAPISID',
  '__Secure-1PSID', '__Secure-3PSID',
  '__Secure-1PAPISID', '__Secure-3PAPISID',
  '__Secure-1PSIDTS', '__Secure-3PSIDTS',
  '__Secure-1PSIDCC', '__Secure-3PSIDCC',
  'LOGIN_INFO', 'PREF', 'VISITOR_INFO1_LIVE',
  'VISITOR_PRIVACY_METADATA', 'SIDCC', 'YSC',
]);

// InnerTube only authenticates a logged-in session when its /youtubei/v1
// requests carry the SAPISIDHASH Authorization family, the account index and
// the origin.
const SAFARI_USER_AGENT =
  'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/15.5 Safari/605.1.15';
const ACCOUNT_ORIGIN = 'https://www.youtube.com';

// Refused clients serve the start of a file, so probe its tail.
const PROBE_BYTES = 1024;
const PROBE_TIMEOUT_MS = 30000;
const PROBE_ATTEMPTS = 3;
const RETRY_DELAY_MS = 500;
const STREAM_HEADERS = {
  accept: '*/*',
  origin: 'https://www.youtube.com',
  referer: 'https://www.youtube.com',
};

// Each client works only with this token kind; order measured.
const PLAN = { VISIONOS: 'none', TV_SIMPLY: 'session', YTMUSIC: 'content' };
const DEFAULT_ORDER = ['VISIONOS', 'TV_SIMPLY', 'YTMUSIC'];
const TEST_ONLY = { IOS: 'none' };
// With a cookies file, try these before the anonymous fallbacks.
// Order measured; TV, TV_SIMPLY, WEB and the embedded clients all fail signed in.
const SIGNED_IN_PLAN = { MWEB: 'content', WEB_CREATOR: 'content', YTMUSIC: 'content' };
const SIGNED_IN_ORDER = ['MWEB', 'WEB_CREATOR', 'YTMUSIC'];
const CLIENTS_ENV = 'TTSPOTIFY_SIDECAR_CLIENTS';
const SIGNED_IN_CLIENTS_ENV = 'TTSPOTIFY_SIDECAR_SIGNED_IN_CLIENTS';

function slog(msg) {
  console.error(`[sidecar] ${msg}`);
}

// Only fixed categories cross into the persistent bot log, never URLs or cookies.
function diagnostic(session, client, result) {
  console.error(`[sidecar diagnostic] session=${session} client=${client} result=${result}`);
}

function messageOf(err) {
  return err instanceof Error ? err.message : String(err);
}

function diagnosticReason(err) {
  const reason = messageOf(err);
  for (const status of ['LIVE_STREAM_OFFLINE', 'LOGIN_REQUIRED', 'UNPLAYABLE']) {
    if (reason.includes(status)) return status;
  }
  if (/HTTP 403|status.?403/.test(reason)) return 'HTTP_403';
  if (/HTTP 429|status.?429/.test(reason)) return 'HTTP_429';
  if (/timeout|timed out/i.test(reason)) return 'timeout';
  if (reason.includes('po-token')) return 'token_failed';
  if (reason.includes('content_length')) return 'missing_size';
  if (reason.includes('no m4a')) return 'missing_audio_format';
  return 'request_failed';
}

const timedFetch = (input, init) => {
  const inherited = init?.signal ?? (input instanceof Request ? input.signal : undefined);
  const timeout = AbortSignal.timeout(15000);
  const signal = inherited ? AbortSignal.any([inherited, timeout]) : timeout;
  return fetch(input, { ...init, signal });
};

function domainIs(domain, site) {
  return domain === site || domain.endsWith(`.${site}`);
}

/** A Netscape cookies file as one Cookie header; YouTube's copy beats Google's. */
function parseCookieFile(text, nowSeconds = Math.floor(Date.now() / 1000)) {
  const jar = new Map();
  for (const raw of text.split(/\r?\n/)) {
    let line = raw.trim();
    if (line.startsWith('#HttpOnly_')) line = line.slice('#HttpOnly_'.length);
    else if (!line || line.startsWith('#')) continue;
    const parts = line.split('\t');
    if (parts.length < 7) continue;
    if (!/^\d+$/.test(parts[4])) continue;
    const expires = Number(parts[4]);
    if (!Number.isSafeInteger(expires) || (expires !== 0 && expires <= nowSeconds)) continue;
    const domain = parts[0].replace(/^\./, '').toLowerCase();
    const [name, value] = [parts[5], parts[6]];
    const youtube = domainIs(domain, 'youtube.com');
    if (!name || !value || !WANTED_COOKIES.has(name)) continue;
    if (!youtube && !domainIs(domain, 'google.com')) continue;
    if (parts[2] !== '/') continue;
    const existing = jar.get(name);
    if (!existing || (youtube && !existing.youtube)) jar.set(name, { value, youtube });
  }
  // youtubei.js signs with SAPISID; some exports carry only the secure copy.
  const secure = jar.get('__Secure-3PAPISID');
  if (!jar.has('SAPISID') && secure) jar.set('SAPISID', secure);
  return [...jar].map(([name, { value }]) => `${name}=${value}`).join('; ');
}

/** Parse only the JSON object literals in ytcfg.set({...}); never eval scripts. */
function pageConfig(html) {
  const result = {};
  const pattern = /ytcfg\.set\s*\(\s*(\{)/g;
  for (const match of html.matchAll(pattern)) {
    const start = (match.index ?? 0) + match[0].length - 1;
    let depth = 0, quoted = false, escaped = false;
    for (let i = start; i < html.length; i++) {
      const char = html[i];
      if (quoted) {
        if (escaped) escaped = false;
        else if (char === '\\') escaped = true;
        else if (char === '"') quoted = false;
      } else if (char === '"') quoted = true;
      else if (char === '{') depth++;
      else if (char === '}' && --depth === 0) {
        try {
          Object.assign(result, JSON.parse(html.slice(start, i + 1)));
        } catch { /* Ignore malformed config blocks. */ }
        break;
      }
    }
  }
  return result;
}

function accountIdentity(config) {
  const sync = typeof config.DATASYNC_ID === 'string' ? config.DATASYNC_ID.split('||') : [];
  return {
    user: typeof config.USER_SESSION_ID === 'string' ? config.USER_SESSION_ID : sync[1] || sync[0] || '',
    page: typeof config.DELEGATED_SESSION_ID === 'string' ? config.DELEGATED_SESSION_ID : sync[1] ? sync[0] : '',
    index: Number.isInteger(Number(config.SESSION_INDEX)) && Number(config.SESSION_INDEX) >= 0
      ? Number(config.SESSION_INDEX) : 0,
  };
}

/** SAPISIDHASH-style Authorization built from the cookie's SID values. */
async function sidAuthorization(cookie, user = '', timestamp = Math.floor(Date.now() / 1000)) {
  const cookies = new Map(
    cookie.split(/;\s*/).map((pair) => {
      const i = pair.indexOf('=');
      return [pair.slice(0, i), pair.slice(i + 1)];
    }),
  );
  const schemes = [
    ['SAPISIDHASH', cookies.get('SAPISID') || cookies.get('__Secure-3PAPISID')],
    ['SAPISID1PHASH', cookies.get('__Secure-1PAPISID')],
    ['SAPISID3PHASH', cookies.get('__Secure-3PAPISID')],
  ];
  const result = [];
  for (const [scheme, sid] of schemes) {
    if (!sid) continue;
    const input = [...(user ? [user] : []), String(timestamp), sid, ACCOUNT_ORIGIN].join(' ');
    const hash = new Uint8Array(await crypto.subtle.digest('SHA-1', new TextEncoder().encode(input)));
    result.push(
      `${scheme} ${timestamp}_${[...hash].map((x) => x.toString(16).padStart(2, '0')).join('')}${user ? '_u' : ''}`,
    );
  }
  return result.join(' ');
}

/** Read the account's own InnerTube context from the signed-in homepage. */
async function bootstrapAccount(cookie, fetchImpl) {
  const response = await fetchImpl(`${ACCOUNT_ORIGIN}/`, {
    headers: {
      Cookie: cookie,
      'User-Agent': SAFARI_USER_AGENT,
      'Accept-Language': 'en-US,en;q=0.9',
    },
    redirect: 'error',
  });
  if (!response.ok) {
    await response.body?.cancel();
    throw new Error(`Account bootstrap returned HTTP ${response.status}`);
  }
  const config = pageConfig(await response.text());
  if (config.LOGGED_IN !== true) {
    throw new Error('Account bootstrap did not confirm login on the YouTube page');
  }
  const context = config.INNERTUBE_CONTEXT;
  if (!context?.client || typeof context.client.visitorData !== 'string') {
    throw new Error('Account bootstrap missing client visitor context');
  }
  return { context, identity: accountIdentity(config), loggedIn: true };
}

/** A fetch that authenticates account /youtubei/v1 requests with the cookie. */
function accountFetch(cookie, identity, base) {
  return async (input, init = {}) => {
    const url = new URL(input instanceof Request ? input.url : String(input));
    if (url.origin !== ACCOUNT_ORIGIN || !url.pathname.startsWith('/youtubei/')) {
      return base(input, init);
    }
    const headers = new Headers(
      init.headers ?? (input instanceof Request ? input.headers : undefined),
    );
    const auth = await sidAuthorization(cookie, identity.user);
    if (!auth) throw new Error('Account cookies have no supported SID for Authorization');
    headers.set('Cookie', cookie);
    headers.set('Authorization', auth);
    headers.set('X-Goog-AuthUser', String(identity.index));
    if (identity.page) headers.set('X-Goog-PageId', identity.page);
    headers.set('X-Origin', url.origin);
    headers.set('X-Youtube-Bootstrap-Logged-In', 'true');
    return base(input, { ...init, headers });
  };
}

function isSignedIn(header) {
  return /(^|;\s*)SAPISID=/.test(header);
}

/**
 * The m4a format to play, from the original audio track. Dubbed tracks share
 * itag 140 and are often listed before the original.
 */
function pickAudioFormat(audio) {
  const m4a = audio.filter((f) => f.itag === 140 || f.mime_type?.includes('audio/mp4'));
  const original = m4a.filter((f) => f.is_original);
  const byDefault = m4a.filter((f) => f.audio_track?.audio_is_default);
  const pool = original.length ? original : byDefault.length ? byDefault : m4a;
  // itag 140: m4a 44.1kHz stereo, what the decoder expects.
  return pool.find((f) => f.itag === 140) ??
    pool.toSorted((a, b) => (b.bitrate ?? 0) - (a.bitrate ?? 0))[0];
}

/** The file's login cookies, or "" with the reason logged. */
async function loadCookiesSidecar(path, failures) {
  let text;
  try {
    text = fs.readFileSync(path, 'utf8');
  } catch (err) {
    const reason = `cookies file unreadable: ${messageOf(err)}`;
    failures.push(reason);
    slog(reason);
    return '';
  }
  const header = parseCookieFile(text);
  if (!isSignedIn(header)) {
    const reason = 'cookies file has no usable YouTube sign-in. Export it while signed in';
    failures.push(reason);
    slog(reason);
    return '';
  }
  slog('cookies loaded: sign-in cookies found, server acceptance not yet verified');
  return header;
}

/** Whether YouTube still accepts the session's sign-in. */
async function accountAnswers(yt) {
  try {
    await yt.account.getInfo();
    return true;
  } catch (err) {
    diagnostic('cookies', 'account', diagnosticReason(err));
    return false;
  }
}

/** A 4xx: retrying will not change it. */
class RefusedError extends Error {}

/** Share successful work per session, but allow the next client to retry failures. */
function retryableSessionCache(create) {
  const entries = new Map();
  return (key) => {
    let pending = entries.get(key);
    if (!pending) {
      pending = Promise.resolve().then(() => create(key)).catch((err) => {
        entries.delete(key);
        throw err;
      });
      entries.set(key, pending);
    }
    return pending;
  };
}

const getMinterSidecar = retryableSessionCache(createMinterSidecar);

async function createMinterSidecar(visitorData) {
  // BotGuard rejects a hand-rolled DOM stub; jsdom is required.
  const dom = new JSDOM('<!DOCTYPE html><html><body></body></html>', {
    url: 'https://www.youtube.com/',
    referrer: 'https://www.youtube.com/',
    userAgent: USER_AGENT,
    pretendToBeVisual: true,
  });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    location: dom.window.location,
    origin: dom.window.origin,
  });
  if (!Reflect.has(globalThis, 'navigator')) {
    Object.defineProperty(globalThis, 'navigator', { value: dom.window.navigator });
  }

  const bgConfig = {
    fetch: timedFetch,
    globalObj: globalThis,
    requestKey: WAA_REQUEST_KEY,
    identifier: visitorData,
  };

  const challenge = await BG.Challenge.create(bgConfig);
  if (!challenge) throw new Error('BotGuard returned no challenge');

  const interpreter = challenge.interpreterJavascript
    ?.privateDoNotAccessOrElseSafeScriptWrappedValue;
  if (!interpreter) throw new Error('BotGuard returned no interpreter');
  new Function(interpreter)();

  // Not BG.PoToken.generate: it discards the minter after one token.
  const botguard = await BG.BotGuardClient.create({
    program: challenge.program,
    globalName: challenge.globalName,
    globalObj: globalThis,
  });
  const webPoSignalOutput = [];
  const botguardResponse = await botguard.snapshot({ webPoSignalOutput });
  const res = await timedFetch(buildURL('GenerateIT', false), {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify([WAA_REQUEST_KEY, botguardResponse]),
  });
  if (!res.ok) throw new Error(`integrity token request answered ${res.status}`);
  const [integrityToken, estimatedTtlSecs, mintRefreshThreshold, websafeFallbackToken] =
    await res.json();
  if (!integrityToken) throw new Error('BotGuard attestation was rejected');
  return await BG.WebPoMinter.create(
    { integrityToken, estimatedTtlSecs, mintRefreshThreshold, websafeFallbackToken },
    webPoSignalOutput,
  );
}

async function tokenFor(kind, client, videoId, visitorData) {
  if (kind === 'none') return undefined;
  let m;
  try {
    m = await getMinterSidecar(visitorData);
  } catch (err) {
    throw new Error(`po-token mint failed: ${messageOf(err)}`);
  }
  const token = await m.mintAsWebsafeString(kind === 'session' ? visitorData : videoId);
  slog(`${client}: token minted (${kind})`);
  return token;
}

/** The total size a "bytes 0-0/12345" Content-Range header gives, or 0. */
function totalFromContentRange(header) {
  const total = header?.match(/\/(\d+)\s*$/)?.[1];
  return total ? Number(total) : 0;
}

async function lengthFromRange(url) {
  try {
    const res = await fetch(url, {
      headers: { ...STREAM_HEADERS, range: 'bytes=0-0' },
      signal: AbortSignal.timeout(PROBE_TIMEOUT_MS),
    });
    await res.body?.cancel();
    return res.status === 206 ? totalFromContentRange(res.headers.get('content-range')) : 0;
  } catch (err) {
    slog(`size lookup failed: ${messageOf(err)}`);
    return 0;
  }
}

async function probeRange(url, start, end) {
  let last;
  for (let attempt = 0; attempt < PROBE_ATTEMPTS; attempt++) {
    if (attempt > 0) {
      await new Promise((r) => setTimeout(r, RETRY_DELAY_MS * attempt));
    }
    try {
      const res = await fetch(url, {
        headers: { ...STREAM_HEADERS, range: `bytes=${start}-${end}` },
        signal: AbortSignal.timeout(PROBE_TIMEOUT_MS),
      });
      const body = new Uint8Array(await res.arrayBuffer());
      const detail = `HTTP ${res.status} at byte ${start}`;
      if (res.status >= 500) throw new Error(detail);
      if (!res.ok) throw new RefusedError(detail);
      if (res.status !== 206 || body.length !== end - start + 1) {
        throw new RefusedError(`range not honoured at byte ${start} (HTTP ${res.status}, ${body.length} bytes)`);
      }
      return;
    } catch (err) {
      if (err instanceof RefusedError) throw err;
      last = err;
    }
  }
  throw last;
}

async function findStream(yt, videoId, client, kind, visitorData) {
  const poToken = await tokenFor(kind, client, videoId, visitorData);

  // Options object required: a bare string silently falls back to WEB.
  const info = await yt.getBasicInfo(videoId, { client, po_token: poToken });

  const status = info.playability_status?.status;
  if (status && status !== 'OK') {
    const reason = info.playability_status?.reason;
    throw new Error(reason ? `playability ${status}: ${reason}` : `playability ${status}`);
  }

  const fmt = pickAudioFormat(
    (info.streaming_data?.adaptive_formats ?? []).filter((f) => f.has_audio && !f.has_video),
  );
  if (!fmt) throw new Error('no m4a audio format');

  // The session has no token, so decipher adds no pot; set this client's own.
  const url = new URL(await fmt.decipher(yt.session.player));
  if (poToken) url.searchParams.set('pot', poToken);
  const contentLength = Number(fmt.content_length ?? 0) || await lengthFromRange(url.toString());
  if (!contentLength) throw new Error('format has no content_length');

  const probeStart = Math.max(0, contentLength - PROBE_BYTES);
  await probeRange(url.toString(), probeStart, contentLength - 1);

  // Metadata dari basic_info (tambahan untuk Nadia: judul/artis/durasi
  // supaya player.py bisa mengisi info dict tanpa yt-dlp).
  const b = info && info.basic_info ? info.basic_info : {};
  return {
    client,
    url: url.toString(),
    contentLength,
    title: textOf(b.title) || '',
    artist: (b.channel && b.channel.name) ? String(b.channel.name) : '',
    duration_secs: typeof b.duration === 'number' ? Math.floor(b.duration) : 0,
  };
}

function clientOrder(env, defaults, plan) {
  const override = process.env[env]?.trim();
  if (override === '-') return [];
  const names = override ? override.split(',').map((s) => s.trim()).filter(Boolean) : defaults;
  return names.map((name) => {
    const kind = plan[name] ?? TEST_ONLY[name];
    if (!kind) throw new Error(`${env} names an unknown client: ${name}`);
    return [name, kind];
  });
}

function failureSummary(failures) {
  // Retain the last failure like TTSpotify, except for an explicit offline event.
  const offline = failures.find((failure) => failure.includes('LIVE_STREAM_OFFLINE'));
  return `all clients failed; last: ${offline ?? failures.at(-1) ?? 'no clients were attempted'}`;
}

/**
 * Jalur stream ala sidecar Fauzan. Mengembalikan { ok, url, ext } seperti
 * cmdStream lama (ext selalu 'm4a' itag 140). Melempar Error kalau semua
 * klien gagal.
 */
async function cmdStreamSidecar(videoId, cookiesPath) {
  let order;
  let signedInOrder;
  try {
    order = clientOrder(CLIENTS_ENV, DEFAULT_ORDER, PLAN);
    signedInOrder = clientOrder(SIGNED_IN_CLIENTS_ENV, SIGNED_IN_ORDER, SIGNED_IN_PLAN);
  } catch (err) {
    throw new Error(messageOf(err));
  }

  const failures = [];
  const cookie = cookiesPath ? await loadCookiesSidecar(cookiesPath, failures) : '';
  if (!cookiesPath) failures.push('no cookies file supplied. Configure YouTube cookies for signed-in playback');
  let accountFailure = failures.at(-1);
  // Give supplied credentials the first chance, before anonymous fallbacks.
  const sessions = cookie
    ? [{ cookie, order: signedInOrder }, { cookie: '', order }]
    : [{ cookie: '', order }];
  for (const attempt of sessions) {
    if (!attempt.order.length) continue;
    const label = attempt.cookie ? 'cookies' : 'anonymous';
    diagnostic(label, 'session', 'starting');
    try {
      // A signed-in attempt must reproduce what the site's own page does:
      // bootstrap the InnerTube context, sign /youtubei/v1 with SAPISIDHASH,
      // and present the Safari UA. Without this the cookies are attached but
      // every account request is treated as anonymous.
      const bootstrap = attempt.cookie
        ? await bootstrapAccount(attempt.cookie, timedFetch)
        : undefined;
      const yt = await Innertube.create({
        cache: new UniversalCache(false),
        cookie: attempt.cookie || undefined,
        user_agent: bootstrap ? SAFARI_USER_AGENT : undefined,
        generate_session_locally: bootstrap ? true : undefined,
        retrieve_innertube_config: bootstrap ? false : undefined,
        account_index: bootstrap?.identity.index,
        on_behalf_of_user: bootstrap?.identity.page || undefined,
        visitor_data: bootstrap ? String(bootstrap.context.client.visitorData) : undefined,
        fetch: bootstrap
          ? accountFetch(attempt.cookie, bootstrap.identity, timedFetch)
          : timedFetch,
      });
      if (bootstrap) {
        Object.assign(yt.session.context.client, bootstrap.context.client);
        Object.assign(yt.session.context.user, bootstrap.context.user ?? {});
        yt.session.context.request ??= { useSsl: true, internalExperimentFlags: [] };
        Object.assign(yt.session.context.request, bootstrap.context.request ?? {});
      }
      const visitorData = yt.session.context.client.visitorData ?? '';
      let last = 'no clients were attempted';
      for (const [client, kind] of attempt.order) {
        diagnostic(label, client, 'starting');
        try {
          const stream = await findStream(yt, videoId, client, kind, visitorData);
          diagnostic(label, client, 'playable');
          slog(`stream ok via ${client} (signedIn=${Boolean(attempt.cookie)})`);
          return {
            ok: true,
            url: stream.url,
            ext: 'm4a',
            title: stream.title || '',
            artist: stream.artist || '',
            duration_secs: stream.duration_secs || 0,
          };
        } catch (err) {
          last = `${client} ${label}: ${messageOf(err)}`;
          failures.push(last);
          slog(last);
          diagnostic(label, client, diagnosticReason(err));
        }
      }
      if (attempt.cookie) {
        const accepted = await accountAnswers(yt);
        diagnostic(label, 'account', accepted ? 'accepted' : 'verification_failed');
        accountFailure = accepted
          ? `account request succeeded with cookies, but playback failed: ${last}`
          : 'account verification failed with these cookies (rejected session or account request failure). Check cookies and network';
        failures.push(accountFailure);
        slog(accountFailure);
      }
    } catch (err) {
      const reason = attempt.cookie
        ? `account verification failed with these cookies (${messageOf(err)})`
        : `${label} session setup failed: ${messageOf(err)}`;
      failures.push(reason);
      if (attempt.cookie) accountFailure = reason;
      slog(reason);
      diagnostic(label, 'session', diagnosticReason(err));
    }
  }
  // Anonymous fallbacks must not hide the account diagnosis.
  if (accountFailure) failures.push(accountFailure);
  throw new Error(failureSummary(failures));
}

// ---------------------------------------------------------------- PO Token
// (Dipakai perintah `player` saja — best-effort. Perintah `stream` kini
// memakai jalur sidecar di atas, dengan minter + token per klien sendiri.)
// Ambil nilai dari protobuf-wrapped field (atau string polos).
function unwrap(v) {
  if (v == null) return '';
  if (typeof v === 'string') return v;
  if (typeof v.private_do_not_access_or_else_safe_script_wrapped_value === 'string')
    return v.private_do_not_access_or_else_safe_script_wrapped_value;
  if (typeof v.private_do_not_access_or_else_trusted_resource_url_wrapped_value === 'string')
    return v.private_do_not_access_or_else_trusted_resource_url_wrapped_value;
  return '';
}

// Cache minter per visitorData (satu proses = satu sesi).
const minterCache = new Map();

// Buat minter BotGuard untuk satu sesi (visitorData). Dipanggil sekali
// per visitorData; hasilnya di-cache dan dipakai ulang untuk tiap token.
async function createMinter(yt, visitorData) {
  // 1. Challenge dari InnerTube.
  const chal = await yt.getAttestationChallenge('ENGAGEMENT_TYPE_UNBOUND');
  const bg = chal && chal.bg_challenge;
  if (!bg) throw new Error('tidak ada bg_challenge');
  const program = bg.program || '';
  const globalName = bg.global_name || '';
  let interpreterJs = unwrap(bg.interpreter_javascript);
  if (!interpreterJs) {
    const url = unwrap(bg.interpreter_url);
    if (!url) throw new Error('tidak ada interpreter');
    const r = await browserFetch(`https:${url}`);
    if (!r.ok) throw new Error(`unduh interpreter HTTP ${r.status}`);
    interpreterJs = await r.text();
  }
  if (!program || !globalName || !interpreterJs) throw new Error('challenge tidak lengkap');
  log('challenge ok, globalName=', globalName);

  // 2. JSDOM untuk navigator/document; VM di realm UTAMA Deno.
  const dom = new JSDOM('<!DOCTYPE html><html><body></body></html>', {
    url: 'https://www.youtube.com/',
    pretendToBeVisual: true,
    runScripts: 'dangerously',
    userAgent: BROWSER_UA,
  });
  const canvasProto = dom.window.HTMLCanvasElement.prototype;
  canvasProto.getContext = function (kind) {
    if (kind !== '2d') return null;
    const gradient = { addColorStop() {} };
    return {
      canvas: this,
      fillStyle: '', strokeStyle: '', font: '10px sans-serif',
      textBaseline: 'alphabetic', textAlign: 'start',
      globalAlpha: 1, globalCompositeOperation: 'source-over',
      lineWidth: 1, shadowBlur: 0, shadowOffsetX: 0, shadowOffsetY: 0,
      fillRect() {}, clearRect() {}, strokeRect() {},
      beginPath() {}, closePath() {}, moveTo() {}, lineTo() {},
      arc() {}, arcTo() {}, ellipse() {}, rect() {},
      fill() {}, stroke() {}, clip() {}, isPointInPath() { return false; },
      fillText() {}, strokeText() {},
      measureText() { return { width: 0, actualBoundingBoxAscent: 0, actualBoundingBoxDescent: 0 }; },
      getImageData(x, y, w, h) { return { width: w, height: h, data: new Uint8ClampedArray(w * h * 4) }; },
      putImageData() {},
      createLinearGradient() { return gradient; },
      createRadialGradient() { return gradient; },
      createPattern() { return null; },
      drawImage() {},
      save() {}, restore() {}, translate() {}, scale() {}, rotate() {},
      transform() {}, setTransform() {}, resetTransform() {},
      setLineDash() {}, getLineDash() { return []; },
      createImageData(w, h) { return { width: w, height: h, data: new Uint8ClampedArray(w * h * 4) }; },
    };
  };
  canvasProto.toDataURL = function () { return ''; };
  // DUA MODE (env YT_BG_ENV):
  //  - "jsdom" (bawaan): VM jalan sebagai <script> di window JSDOM.
  //  - "mediastreamer": VM di realm UTAMA Deno via new Function +
  //    globalThis.navigator/window/document = jsdom (cara MediaStreamer).
  const bgEnv = process.env.YT_BG_ENV || 'jsdom';
  let globalObject;
  let userInteractionElement;
  if (bgEnv === 'mediastreamer') {
    Object.defineProperty(globalThis, 'navigator', { value: dom.window.navigator, configurable: true });
    globalThis.window = globalThis;
    globalThis.document = dom.window.document;
    new Function(interpreterJs)();
    if (!globalThis[globalName]) throw new Error('global VM tidak terbentuk');
    globalObject = globalThis;
    userInteractionElement = dom.window.document.documentElement;
    log('VM BotGuard ok (realm utama Deno + navigator jsdom)');
  } else {
    const script = dom.window.document.createElement('script');
    script.textContent = interpreterJs;
    dom.window.document.head.appendChild(script);
    if (!dom.window[globalName]) throw new Error('global VM tidak terbentuk');
    globalObject = dom.window;
    userInteractionElement = dom.window.document.documentElement;
    log('VM BotGuard ok (jsdom)');
  }

  // 3. BotGuardClient + snapshot (TANPA contentBinding).
  const botguard = await BG.BotGuardClient.create({
    program,
    globalName,
    globalObj: globalObject,
    userInteractionElement,
  });
  const webPoSignalOutput = [];
  const botguardResponse = await botguard.snapshot({ webPoSignalOutput });
  if (!botguardResponse) throw new Error('snapshot kosong');
  log('snapshot ok');

  // 4. Integrity token via WAA GenerateIT.
  const itResp = await browserFetch(buildURL('GenerateIT', false), {
    method: 'POST',
    headers: getHeaders(),
    body: JSON.stringify([WAA_REQUEST_KEY, botguardResponse]),
  });
  if (!itResp.ok) throw new Error(`GenerateIT HTTP ${itResp.status}`);
  const itJson = await itResp.json();
  const [integrityToken, estimatedTtlSecs, mintRefreshThreshold, websafeFallbackToken] = itJson;
  if (!integrityToken) throw new Error('BotGuard attestation was rejected');
  const integrityTokenResponse = { integrityToken, estimatedTtlSecs, mintRefreshThreshold, websafeFallbackToken };
  log('integrity token ok');

  // 5. Minter.
  let minter;
  if (bgEnv === 'mediastreamer') {
    minter = await BG.WebPoMinter.create(integrityTokenResponse, webPoSignalOutput);
  } else {
    const getMinter = webPoSignalOutput[0];
    if (typeof getMinter !== 'function') throw new Error('PMD:Undefined (tidak ada getMinter)');
    const mintCallback = await getMinter(base64ToU8(integrityToken));
    if (typeof mintCallback !== 'function') throw new Error('APF:Failed (minter bukan fungsi)');
    minter = {
      async mintAsWebsafeString(identifier) {
        const mintBytes = await mintCallback(new TextEncoder().encode(identifier));
        if (!mintBytes || typeof mintBytes.length !== 'number' || mintBytes.length === 0) throw new Error('mint kosong');
        return u8ToBase64(new Uint8Array(mintBytes), true);
      },
    };
  }
  log('minter ok');
  return minter;
}

// Buat PO Token terikat `contentBinding` (videoId / visitorData).
// Minter dibuat sekali per visitorData (sesi) lalu dipakai ulang.
// Mengembalikan token string, atau null kalau ada langkah yang gagal.
async function generatePoToken(yt, contentBinding, visitorData) {
  try {
    const key = visitorData || 'anon';
    let minter = minterCache.get(key);
    if (!minter) {
      minter = await createMinter(yt, visitorData);
      minterCache.set(key, minter);
    }
    const poToken = await minter.mintAsWebsafeString(contentBinding);
    if (!poToken) throw new Error('mint kosong');
    log('PO token ok (', String(contentBinding).slice(0, 12), '...)');
    return poToken;
  } catch (e) {
    warn('PO Token gagal:', errorDetail(e), '— lanjut tanpa token.');
    return null;
  }
}

// ---------------------------------------------------------------- session
// Buat sesi youtubei.js ala MediaStreamer:
//   1. Bootstrap homepage (cookie + UA browser) -> visitorData asli akun.
//   2. fetch = browserFetch (UA browser di semua request).
//   3. Player hanya untuk stream/player; kalau Player.create gagal,
//      ulangi tanpa player supaya pencarian tetap jalan.
async function createSession(cookieHeader, visitorData, needPlayer) {
  const bootstrap = cookieHeader ? await bootstrapSession(cookieHeader) : null;
  const vd = (bootstrap && bootstrap.visitorData) || visitorData || '';
  const sessionMode = process.env.YT_SESSION_MODE || 'local';
  const config = {
    cookie: cookieHeader,
    lang: 'id',
    location: 'ID',
    user_agent: BROWSER_UA,
    fetch: browserFetch,
  };
  if (sessionMode === 'local') {
    config.generate_session_locally = true;
    config.retrieve_innertube_config = false;
  }
  if (vd) config.visitor_data = vd;
  if (needPlayer) {
    try {
      return await Innertube.create(config);
    } catch (e) {
      warn('buat sesi + player gagal:', errorDetail(e), '— coba lagi tanpa player.');
    }
  }
  config.retrieve_player = false;
  return Innertube.create(config);
}

// ---------------------------------------------------------------- mapping
function textOf(t) {
  if (t == null) return '';
  if (typeof t === 'string') return t;
  if (typeof t.text === 'string') return t.text;
  if (typeof t.toString === 'function') {
    try {
      const s = t.toString();
      if (s && s !== '[object Object]') return s;
    } catch { /* abaikan */ }
  }
  return '';
}
function secsOf(d) {
  if (d == null) return 0;
  if (typeof d === 'number') return Math.floor(d);
  if (typeof d.seconds === 'number') return Math.floor(d.seconds);
  return 0;
}
function artistName(item) {
  if (Array.isArray(item.artists) && item.artists.length) {
    return item.artists.map((a) => (typeof a === 'string' ? a : a.name || '')).filter(Boolean).join(', ');
  }
  if (item.author && typeof item.author.name === 'string') return item.author.name;
  if (typeof item.artist === 'string') return item.artist;
  return '';
}

// Lagu dari hasil YouTube Musik (MusicResponsiveListItem).
function songFromItem(item) {
  if (!item || !item.id) return null;
  return {
    video_id: String(item.id),
    title: textOf(item.title),
    artist: artistName(item),
    duration_secs: secsOf(item.duration),
    kind: 'song',
  };
}
// Video dari hasil YouTube biasa (Video). Tolak live / upcoming / shorts.
function videoFromItem(item) {
  if (!item || !item.video_id) return null;
  if (item.is_live || item.is_upcoming) return null;
  return {
    video_id: String(item.video_id),
    title: textOf(item.title),
    artist: item.author && typeof item.author.name === 'string' ? item.author.name : '',
    duration_secs: secsOf(item.duration),
    kind: 'video',
  };
}

// ---------------------------------------------------------------- perintah
async function cmdSearchSong(yt, query) {
  const res = await yt.music.search(query, { type: 'song' });
  const out = [];
  const shelves = res && res.contents ? res.contents : [];
  for (const shelf of shelves) {
    const items = shelf && shelf.contents ? shelf.contents : [];
    for (const item of items) {
      if (item && item.item_type && item.item_type !== 'song') continue;
      const s = songFromItem(item);
      if (s) out.push(s);
    }
  }
  return { ok: true, results: out };
}

async function cmdSearchVideo(yt, query) {
  const res = await yt.search(query, { type: 'video' });
  const out = [];
  const items = res && res.results ? res.results : [];
  for (const item of items) {
    if (!item || item.type !== 'Video') continue;
    const v = videoFromItem(item);
    if (v) out.push(v);
  }
  return { ok: true, results: out };
}

async function cmdPlayer(yt, videoId, poToken) {
  // Cara MediaStreamer: getBasicInfo (bukan getInfo) + client eksplisit.
  const info = await yt.getBasicInfo(videoId, { client: 'WEB', po_token: poToken || undefined });
  const b = info && info.basic_info ? info.basic_info : {};
  return {
    ok: true,
    video_id: String(b.id || videoId),
    title: textOf(b.title) || '',
    artist: (b.channel && b.channel.name) ? String(b.channel.name) : '',
    duration_secs: typeof b.duration === 'number' ? Math.floor(b.duration) : 0,
    kind: 'video',
  };
}

async function cmdRadio(yt, videoId) {
  const panel = await yt.music.getUpNext(videoId, true);
  const out = [];
  const items = panel && panel.contents ? panel.contents : [];
  for (const item of items) {
    const v = item && item.video_id ? {
      video_id: String(item.video_id),
      title: textOf(item.title),
      artist: artistName(item),
      duration_secs: secsOf(item.duration),
      kind: 'song',
    } : null;
    if (v) out.push(v);
  }
  return { ok: true, results: out };
}

async function cmdTopHits(yt, country, limit) {
  // Charts YouTube Musik lewat Explore: cari shelf "Charts"/"Top".
  const explore = await yt.music.getExplore();
  const sections = explore && explore.sections ? explore.sections : [];
  const out = [];
  for (const section of sections) {
    const title = textOf(section && section.header && section.header.title).toLowerCase();
    const isChart = title.includes('chart') || title.includes('top') || title.includes('tangga');
    if (!isChart) continue;
    const items = section && section.contents ? section.contents : [];
    for (const item of items) {
      const s = songFromItem(item);
      if (s) out.push(s);
      if (out.length >= limit) break;
    }
    if (out.length) break;
  }
  if (!out.length) throw new Error('charts tidak ditemukan');
  return { ok: true, results: out.slice(0, limit) };
}

// ---------------------------------------------------------------- main (daemon)
// Proses helper yang HIDUP TERUS. Sesi YouTube dibuat SEKALI dan dipakai
// ulang untuk semua permintaan, persis cara kerja MediaStreamer (Fauzan).
// Protokol: baca satu baris JSON per permintaan dari stdin,
//   {"id": N, "cmd": "<perintah>", "args": ["..."]}
// tulis satu baris JSON per jawaban ke stdout,
//   {"id": N, "ok": true, ...}  atau  {"id": N, "ok": false, "error": "..."}
// Semua log/diagnostik ke stderr (stdout WAJIB bersih JSON).
// Perintah: search-song, search-video, stream, player, radio, top-hits.
// Sesi dibuat malas (lazy) saat permintaan pertama, lalu dipakai ulang.
// Kalau sesi rusak/kedaluwarsa, sesi dibuat ulang di permintaan berikut.

let cookiesPath = '';
let cookieHeader = '';
let visitorData = '';
let ytSession = null; // sesi Innertube persisten (dibuat sekali)

async function ensureSession() {
  if (ytSession) return ytSession;
  // Cookies (boleh kosong -> sesi anonim).
  cookieHeader = '';
  visitorData = '';
  if (cookiesPath) {
    try {
      const contents = fs.readFileSync(cookiesPath, 'utf8');
      const parsed = parseCookies(contents);
      cookieHeader = parsed.header;
      visitorData = parsed.visitorData;
    } catch (e) {
      warn('cookies tidak bisa dibaca:', e.message, '— lanjut tanpa cookies.');
    }
  }
  // needPlayer=true: player dibutuhkan findStream (decipher URL).
  ytSession = await createSession(cookieHeader, visitorData, true);
  return ytSession;
}

function dropSession() {
  ytSession = null;
}

// Stream memakai sesi persisten dulu (findStream per klien, urutan sama
// seperti sidecar Fauzan). Kalau semua gagal, jatuh ke cmdStreamSidecar
// (sesi baru) sebagai cadangan.
async function cmdStreamDaemon(videoId) {
  let yt;
  try {
    yt = await ensureSession();
  } catch (e) {
    warn('sesi persisten gagal dibuat, pakai jalur sidecar:', errorDetail(e));
    return await cmdStreamSidecar(videoId, cookiesPath);
  }
  const vd = yt.session?.context?.client?.visitorData || visitorData || '';
  let order;
  let signedInOrder;
  try {
    order = clientOrder(CLIENTS_ENV, DEFAULT_ORDER, PLAN);
    signedInOrder = clientOrder(SIGNED_IN_CLIENTS_ENV, SIGNED_IN_ORDER, SIGNED_IN_PLAN);
  } catch (err) {
    throw new Error(messageOf(err));
  }
  const attempts = cookieHeader ? signedInOrder.concat(order) : order;
  const failures = [];
  for (const [client, kind] of attempts) {
    try {
      const stream = await findStream(yt, videoId, client, kind, vd);
      slog(`stream ok via ${client} (daemon, sesi dipakai ulang)`);
      return {
        ok: true,
        url: stream.url,
        ext: 'm4a',
        title: stream.title || '',
        artist: stream.artist || '',
        duration_secs: stream.duration_secs || 0,
      };
    } catch (err) {
      failures.push(`${client}: ${messageOf(err)}`);
    }
  }
  // Sesi persisten tidak bisa untuk lagu ini (mis. sesi basi) — buang
  // sesi supaya permintaan berikut bikin sesi baru, lalu coba jalur
  // sidecar (sesi baru) sebagai cadangan.
  warn('stream sesi persisten gagal semua, coba jalur sidecar:', failures.at(-1) || '');
  dropSession();
  try {
    return await cmdStreamSidecar(videoId, cookiesPath);
  } catch (e) {
    throw new Error(`stream gagal (sesi persisten + sidecar): ${messageOf(e)}`);
  }
}

async function handleRequest(req) {
  const cmd = req.cmd;
  const rest = Array.isArray(req.args) ? req.args : [];
  const KNOWN = ['search-song', 'search-video', 'stream', 'player', 'radio', 'top-hits'];
  if (!KNOWN.includes(cmd)) {
    return { ok: false, error: `perintah tidak dikenal: ${cmd}` };
  }
  try {
    switch (cmd) {
      case 'search-song': {
        if (!rest[0]) throw new Error('query kosong');
        const yt = await ensureSession();
        return await cmdSearchSong(yt, rest[0]);
      }
      case 'search-video': {
        if (!rest[0]) throw new Error('query kosong');
        const yt = await ensureSession();
        return await cmdSearchVideo(yt, rest[0]);
      }
      case 'stream': {
        if (!rest[0]) throw new Error('videoId kosong');
        return await cmdStreamDaemon(rest[0]);
      }
      case 'player': {
        if (!rest[0]) throw new Error('videoId kosong');
        const yt = await ensureSession();
        const needPo = process.env.YT_NO_PO !== '1';
        let poToken = null;
        if (needPo) {
          const bindingMode = process.env.YT_PO_BINDING || 'video';
          const binding = bindingMode === 'visitor' ? visitorData : rest[0];
          poToken = await generatePoToken(yt, binding || visitorData || 'visitor', visitorData);
        }
        return await cmdPlayer(yt, rest[0], poToken);
      }
      case 'radio': {
        if (!rest[0]) throw new Error('videoId kosong');
        const yt = await ensureSession();
        return await cmdRadio(yt, rest[0]);
      }
      case 'top-hits': {
        const yt = await ensureSession();
        const limit = parseInt(rest[1] || '10', 10) || 10;
        return await cmdTopHits(yt, rest[0] || 'id', limit);
      }
      default:
        throw new Error(`perintah tidak dikenal: ${cmd}`);
    }
  } catch (e) {
    // Sesi rusak bisa bikin semua perintah gagal beruntun; buang sesi
    // supaya permintaan berikut mencoba sesi baru.
    if (String((e && e.message) || e).includes('session') || String((e && e.message) || e).includes('sesi')) {
      dropSession();
    }
    return { ok: false, error: String((e && e.message) || e) };
  }
}

async function main() {
  const argv = process.argv.slice(2);
  cookiesPath = process.env.YT_COOKIES || '';
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === '--cookies' && i + 1 < argv.length) {
      cookiesPath = argv[++i];
    }
  }
  console.error('[yt-daemon] siap, cookies:', cookiesPath || '(tidak ada)');
  // Baca stdin baris demi baris (Deno: TextDecoderStream + readline).
  const decoder = new TextDecoder();
  let buf = '';
  const stdin = Deno.stdin.readable.getReader();
  try {
    for (;;) {
      const { done, value } = await stdin.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      let nl;
      while ((nl = buf.indexOf('\n')) >= 0) {
        const line = buf.slice(0, nl).trim();
        buf = buf.slice(nl + 1);
        if (!line) continue;
        let req;
        try {
          req = JSON.parse(line);
        } catch {
          process.stdout.write(JSON.stringify({ id: null, ok: false, error: 'permintaan bukan JSON' }) + '\n');
          continue;
        }
        const id = req.id ?? null;
        let res;
        try {
          res = await handleRequest(req);
        } catch (e) {
          res = { ok: false, error: String((e && e.message) || e) };
        }
        res.id = id;
        // Pastikan ok selalu ada (fungsi cmd mengembalikan ok:true).
        if (typeof res.ok !== 'boolean') res.ok = true;
        process.stdout.write(JSON.stringify(res) + '\n');
      }
    }
  } finally {
    stdin.releaseLock();
  }
  console.error('[yt-daemon] stdin ditutup, keluar.');
}

main().catch((e) => {
  console.error('[yt-daemon] fatal:', String((e && e.message) || e));
  Deno.exit(0);
});
