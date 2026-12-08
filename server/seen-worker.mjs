const repository = 'Optirent/RSS-GPT';
const repoPath = '/repos/' + repository;
const branch = 'main';
const radarOrigin = 'https://optirent.github.io';
const historyPath = 'docs/optirent-ausschreibungen-historie.json';
const deltaPath = 'docs/optirent-ausschreibungen-neu.json';
const hexId = /^[a-f0-9]{64}$/;
const commitId = /^[a-f0-9]{40}$/;
const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/;
const encoder = new TextEncoder();
const maxBody = 72 * 1024;
const cors = {
  'Access-Control-Allow-Origin': radarOrigin,
  'Access-Control-Allow-Methods': 'POST, OPTIONS',
  'Access-Control-Allow-Headers': 'Content-Type, X-Radar-Signature',
  'Cache-Control': 'no-store',
  'X-Content-Type-Options': 'nosniff'
};

class RadarError extends Error {
  constructor(status, code) {
    super(code);
    this.status = status;
  }
}

function assert(condition, status, code) {
  if (!condition) throw new RadarError(status, code);
}

function encode64(bytes) {
  let binary = '';
  for (let offset = 0; offset < bytes.length; offset += 16384) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + 16384));
  }
  return btoa(binary);
}

function url64(bytes) {
  return encode64(bytes).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

function unbase64(value) {
  return Uint8Array.from(atob(value.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));
}

async function digest(value) {
  const bytes = typeof value === 'string' ? encoder.encode(value) : value;
  const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
  return Array.from(hash, byte => byte.toString(16).padStart(2, '0')).join('');
}

async function readBody(request) {
  assert(request.headers.get('Content-Type')?.split(';')[0] === 'application/json', 415, 'content_type');
  const reader = request.body?.getReader();
  assert(reader, 400, 'selection');
  const buffer = new Uint8Array(maxBody);
  let length = 0;
  for (;;) {
    const {value, done} = await reader.read();
    if (done) break;
    if (length + value.length > maxBody) {
      await reader.cancel();
      throw new RadarError(413, 'selection_size');
    }
    buffer.set(value, length);
    length += value.length;
  }
  const bytes = buffer.subarray(0, length);
  try {
    return {bytes, value: JSON.parse(new TextDecoder('utf-8', {fatal: true}).decode(bytes))};
  } catch {
    throw new RadarError(400, 'selection');
  }
}

async function verifyDevice(env, body, signature) {
  const {request_id, device_id, issued_at} = body.value ?? {};
  const now = Date.now();
  assert(uuid.test(request_id) && hexId.test(device_id) && Number.isSafeInteger(issued_at),
    400, 'selection');
  assert(Math.abs(now - issued_at) <= 5 * 60 * 1000, 400, 'device_time');
  const publicKey = JSON.parse(env.RADAR_DEVICES || '{}')[device_id];
  assert(typeof publicKey === 'string' && /^[A-Za-z0-9_-]{87}$/.test(publicKey), 403, 'device');
  assert(signature && /^[A-Za-z0-9_-]{86}$/.test(signature), 403, 'device');
  const keyBytes = unbase64(publicKey);
  assert(await digest(keyBytes) === device_id, 503, 'configuration');
  const key = await crypto.subtle.importKey('raw', keyBytes, {name: 'ECDSA', namedCurve: 'P-256'}, false, ['verify']);
  const valid = await crypto.subtle.verify({name: 'ECDSA', hash: 'SHA-256'}, key,
    unbase64(signature), body.bytes);
  assert(valid, 403, 'device');
  return new Date(now).toISOString();
}

async function github(path, token, options = {}) {
  return fetch('https://api.github.com' + path, {
    method: options.method || 'GET',
    headers: {
      Accept: options.accept || 'application/vnd.github+json',
      Authorization: 'Bearer ' + token,
      'User-Agent': 'Optirent-Radar-Seen',
      'X-GitHub-Api-Version': '2022-11-28',
      ...(options.body && {'Content-Type': 'application/json'})
    },
    body: options.body && JSON.stringify(options.body)
  });
}

async function githubJson(path, token, options) {
  const response = await github(path, token, options);
  assert(response.ok, 503, 'repository');
  return response.json();
}

async function installToken(env) {
  assert(/^\d+$/.test(env.GITHUB_APP_ID) && typeof env.GITHUB_APP_KEY === 'string', 503, 'configuration');
  const seconds = Math.floor(Date.now() / 1000);
  const pkcs8 = unbase64(env.GITHUB_APP_KEY.replace(/-----[^-]+-----|\s/g, ''));
  const key = await crypto.subtle.importKey('pkcs8', pkcs8,
    {name: 'RSASSA-PKCS1-v1_5', hash: 'SHA-256'}, false, ['sign']);
  const unsigned = url64(encoder.encode('{"alg":"RS256","typ":"JWT"}')) + '.'
    + url64(encoder.encode(JSON.stringify({iat: seconds - 30, exp: seconds + 540, iss: env.GITHUB_APP_ID})));
  const signature = new Uint8Array(await crypto.subtle.sign('RSASSA-PKCS1-v1_5', key, encoder.encode(unsigned)));
  const jwt = unsigned + '.' + url64(signature);
  const installation = await githubJson(repoPath + '/installation', jwt);
  const access = await githubJson('/app/installations/' + installation.id + '/access_tokens', jwt, {
    method: 'POST', body: {repositories: ['RSS-GPT'], permissions: {contents: 'write'}}
  });
  assert(typeof access.token === 'string', 503, 'configuration');
  return access.token;
}

async function tip(token) {
  const ref = await githubJson(repoPath + '/git/ref/heads/' + branch, token);
  assert(commitId.test(ref.object?.sha), 503, 'repository');
  return ref.object.sha;
}

function readRepoFile(path, commit, token) {
  return githubJson(repoPath + '/contents/' + path + '?ref=' + commit, token,
    {accept: 'application/vnd.github.raw+json'});
}

function pending(event) {
  return event.report_required && !event.seen_at && !event.reported_at;
}

function openIds(delta) {
  assert(delta.schema === 1 && Array.isArray(delta.pending_events)
    && delta.pending_events.length === delta.counts?.pending_events, 503, 'repository');
  const ids = new Set(delta.pending_events.map(event => event.id));
  assert(ids.size === delta.pending_events.length
    && delta.pending_events.every(event => hexId.test(event.id) && pending(event)), 503, 'repository');
  return ids;
}

export async function selectionIds(selection, snapshot) {
  const open = openIds(snapshot);
  const mode = selection.mode;
  assert(mode === 'single' || mode === 'all', 400, 'selection');
  if (mode === 'all' && !('event_ids' in selection)) {
    const ids = [...open].sort();
    assert(ids.length && selection.event_ids_sha256 === await digest(JSON.stringify(ids)), 409, 'snapshot');
    return ids;
  }
  const ids = selection.event_ids;
  assert(Array.isArray(ids) && ids.length && ids.every(id => typeof id === 'string' && hexId.test(id))
    && new Set(ids).size === ids.length, 400, 'selection');
  assert((mode === 'single' ? ids.length === 1 : ids.length === open.size)
    && ids.every(id => open.has(id)), 409, 'snapshot');
  return [...ids].sort();
}

export function updateProjection(history, latest, ids, selection, seenAt, fingerprint) {
  assert(history.schema === 1 && Array.isArray(history.events) && Array.isArray(latest.daily_events),
    503, 'repository');
  const open = openIds(latest);
  const seenId = 'radar-web:' + selection.request_id;
  const prior = (history.seen_receipts ?? []).find(receipt => receipt.seen_id === seenId);
  if (prior) {
    assert(prior.request_sha256 === fingerprint, 409, 'request_conflict');
    return 0;
  }
  const events = new Map(history.events.map(event => [event.id, event]));
  assert(events.size === history.events.length
    && history.events.filter(pending).length === open.size
    && [...open].every(id => events.has(id) && pending(events.get(id))), 503, 'repository');
  const affected = ids.map(id => events.get(id));
  assert(affected.every(event => event?.report_required && Date.parse(event.observed_at) <= Date.parse(seenAt)),
    409, 'snapshot');
  const unseen = affected.filter(event => !event.seen_at);
  if (!unseen.length) return 0;
  const changes = new Set(unseen.map(event => event.id));
  history.seen_receipts ??= [];
  history.seen_receipts.push({
    seen_id: seenId,
    event_ids: ids,
    seen_at: seenAt,
    snapshot_commit: selection.snapshot_commit,
    actor: 'browser:' + selection.device_id,
    evidence: seenId,
    request_sha256: fingerprint
  });
  for (const event of [...unseen, ...latest.daily_events.filter(event => changes.has(event.id))]) {
    event.seen_at = seenAt;
    event.seen_id = seenId;
  }
  latest.pending_events = latest.pending_events.filter(event => !changes.has(event.id));
  latest.counts.pending_events = latest.pending_events.length;
  latest.counts.seen_events = history.events.filter(event => event.seen_at).length;
  return unseen.length;
}

async function commit(token, head, history, latest) {
  const response = await githubJson('/graphql', token, {
    method: 'POST',
    body: {
      query: 'mutation($input: CreateCommitOnBranchInput!) { createCommitOnBranch(input: $input) { commit { oid } } }',
      variables: {input: {
        branch: {repositoryNameWithOwner: repository, branchName: branch},
        message: {headline: 'OPTIRENT: Gesehen-Bestätigung aus der Webansicht'},
        expectedHeadOid: head,
        fileChanges: {additions: [[historyPath, history], [deltaPath, latest]].map(([path, value]) => ({
          path, contents: encode64(encoder.encode(JSON.stringify(value, null, 2) + '\n'))
        }))}
      }}
    }
  });
  const sha = response.data?.createCommitOnBranch?.commit.oid;
  if (commitId.test(sha)) return sha;
  // The next attempt reloads main and applies the same signed selection.
  assert(await tip(token) !== head, 503, 'repository');
  return null;
}

async function confirm(env, body, seenAt) {
  const selection = body.value;
  assert(commitId.test(selection.snapshot_commit), 400, 'selection');
  const token = await installToken(env);
  const firstHead = await tip(token);
  if (selection.snapshot_commit !== firstHead) {
    const compare = await githubJson(repoPath + '/compare/' + selection.snapshot_commit
      + '...' + firstHead + '?per_page=1', token);
    assert(compare.status === 'ahead', 409, 'snapshot');
  }
  const ids = await selectionIds(selection, await readRepoFile(deltaPath, selection.snapshot_commit, token));
  const fingerprint = await digest(body.bytes);
  let head = firstHead;
  for (let attempt = 0; attempt < 4; attempt++) {
    const [history, latest] = await Promise.all([
      readRepoFile(historyPath, head, token), readRepoFile(deltaPath, head, token)
    ]);
    const changed = updateProjection(history, latest, ids, selection, seenAt, fingerprint);
    if (!changed) return {saved: true, commit: head};
    const saved = await commit(token, head, history, latest);
    if (saved) return {saved: true, commit: saved};
    head = await tip(token);
  }
  throw new RadarError(503, 'busy');
}

export default {
  async fetch(request, env) {
    const path = new URL(request.url).pathname;
    if (path === '/' && request.method === 'GET') {
      return new Response('OPTIRENT Radar – Gesehen-Dienst', {headers: {
        'Content-Type': 'text/plain; charset=utf-8', 'Cache-Control': 'no-store'
      }});
    }
    if (path !== '/v1/seen') return new Response('Not found', {status: 404});
    if (request.headers.get('Origin') !== radarOrigin) return new Response('Forbidden', {status: 403});
    if (request.method === 'OPTIONS') return new Response(null, {status: 204, headers: cors});
    const json = (value, status) => Response.json(value, {status, headers: cors});
    if (request.method !== 'POST') return json({error: 'method'}, 405);
    try {
      const body = await readBody(request);
      const seenAt = await verifyDevice(env, body, request.headers.get('X-Radar-Signature'));
      if (body.value.mode === 'verify_device') {
        // Check the installed app and its target without creating a receipt.
        const token = await installToken(env);
        await tip(token);
        return json({ready: true}, 200);
      }
      return json(await confirm(env, body, seenAt), 200);
    } catch (problem) {
      if (problem instanceof RadarError) return json({error: problem.message}, problem.status);
      console.error('OPTIRENT Gesehen-Dienst: request failed', problem.name);
      return json({error: 'service'}, 503);
    }
  }
};
