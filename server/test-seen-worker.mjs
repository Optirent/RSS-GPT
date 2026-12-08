import assert from 'node:assert/strict';
import {test} from 'node:test';
import worker, {selectionIds, updateProjection} from './seen-worker.mjs';

const snapshot = 'a'.repeat(40);
const deviceId = 'c'.repeat(64);
const events = ['d', 'e', 'f'].map((character, i) => ({
  id: character.repeat(64), report_required: true, observed_at: '2026-12-01T10:00:00Z',
  reported_at: i === 2 ? '2026-12-01T11:00:00Z' : null,
  receipt_id: i === 2 ? 'chat-report' : null
}));
const original = {
  schema: 1, pending_events: events.slice(0, 2), daily_events: events,
  counts: {pending_events: 2, seen_events: 0}
};
const repo = {schema: 1, events, records: {example: {event_ids: events.map(event => event.id)}},
  receipts: [{report_id: 'chat-report', event_ids: [events[2].id]}]};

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
