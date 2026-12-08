import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';
import worker, {selectionIds, updateProjection} from './seen-worker.mjs';

const read = file => JSON.parse(readFileSync(new URL('../docs/' + file, import.meta.url), 'utf8'));
const original = read('optirent-ausschreibungen-neu.json');
const repo = read('optirent-ausschreibungen-historie.json');
const snapshot = 'a'.repeat(40);
const deviceId = 'c'.repeat(64);

test('only the selected event closes and the previous delivery data stays intact', async () => {
  const history = structuredClone(repo);
  const latest = structuredClone(original);
  const selected = {
    snapshot_commit: snapshot, mode: 'single', event_ids: [latest.pending_events[0].id],
    device_id: deviceId, request_id: 'a7b793dd-08b0-4c79-bbbe-6088711a7703'
  };
  const ids = await selectionIds(selected, original);
  assert.equal(updateProjection(history, latest, ids, selected, '2026-12-31T12:00:00Z', 'proof'), 1);
  assert.equal(updateProjection(history, latest, ids, selected, '2026-12-31T12:00:00Z', 'proof'), 0);
  assert.deepEqual(history.receipts, repo.receipts);
  assert.deepEqual(history.records, repo.records);
  assert.deepEqual(latest.pending_events, original.pending_events.slice(1));
  assert.equal(history.events.find(event => event.id === ids[0]).reported_at, null);
});

test('incomplete bulk lists and unknown IDs are rejected', async () => {
  await assert.rejects(selectionIds({mode: 'all', event_ids: [original.pending_events[0].id]}, original),
    {message: 'snapshot'});
  await assert.rejects(selectionIds({mode: 'single', event_ids: ['0'.repeat(64)]}, original),
    {message: 'snapshot'});
});

test('unsigned requests never reach GitHub', async () => {
  const request = new Request('https://radar.example/v1/seen', {
    method: 'POST', headers: {Origin: 'https://optirent.github.io', 'Content-Type': 'application/json'},
    body: JSON.stringify({device_id: deviceId, request_id: 'a7b793dd-08b0-4c79-bbbe-6088711a7703', issued_at: Date.now()})
  });
  assert.equal((await worker.fetch(request, {})).status, 403);
});
