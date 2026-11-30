const { test } = require('node:test');
const assert = require('node:assert/strict');
const { register } = require('../frontend/node_modules/tsx/dist/cjs/api/index.cjs');
register();

const { api, request, requestRawJson } = require('../frontend/src/api/client.ts');
const selection = require('../frontend/src/stores/selectionStore.ts');
const transfers = require('../frontend/src/stores/transferStore.ts');
const auth = require('../frontend/src/stores/authStore.ts');
const covers = require('../frontend/src/utils/coverLoader.ts');
const { formatElapsed, localReaderHref } = require('../frontend/src/utils/format.ts');
const { parseQueueInput } = require('../frontend/src/utils/queueParser.ts');
const { parseHashRoute } = require('../frontend/src/stores/routerStore.ts');

test('JSON body cancellation preserves caller and timeout errors for both envelopes', async (t) => {
  const originalFetch = global.fetch;
  t.after(() => { global.fetch = originalFetch; });
  global.fetch = async (_url, { signal }) => ({
    status: 200, ok: true,
    json: () => new Promise((_, reject) => {
      signal.addEventListener('abort', () => reject(new DOMException('cancel', 'AbortError')), { once: true });
    }),
  });
  for (const requestJson of [request, requestRawJson]) {
    const controller = new AbortController();
    const pending = requestJson('/fixture', { signal: controller.signal });
    await Promise.resolve();
    controller.abort();
    await assert.rejects(pending, { code: 'ABORTED' });
    await assert.rejects(requestJson('/fixture', { timeout: 5 }), { code: 'TIMEOUT' });
  }
  global.fetch = async () => { throw new TypeError('network'); };
  await assert.rejects(requestRawJson('/fixture'), { code: 'NETWORK' });
});

test('download events invalidate outstanding lists and an empty snapshot clears history', async (t) => {
  let source;
  const original = { window: global.window, EventSource: global.EventSource, list: api.listDownloads };
  const pending = [];
  global.window = {};
  global.EventSource = class extends EventTarget {
    constructor() { super(); source = this; }
    close() {}
    send(type, data) { this.dispatchEvent(new MessageEvent(type, { data: JSON.stringify(data) })); }
  };
  api.listDownloads = () => new Promise((resolve) => pending.push(resolve));
  t.after(() => {
    transfers.closeSseStream();
    global.window = original.window;
    global.EventSource = original.EventSource;
    api.listDownloads = original.list;
  });
  const task = { task_id: 'stage3', type: 'album', jm_id: '123', status: 'running' };
  let list = transfers.refreshDownloads();
  pending.shift()({ tasks: [task] });
  await list;
  list = transfers.refreshDownloads();
  source.send('status', { ...task, status: 'completed' });
  pending.shift()({ tasks: [task] });
  await list;
  assert.equal(transfers.getTransfersSnapshot().tasks[0].status, 'completed');
  source.send('progress', { ...task, progress: { percentage: 37 } });
  assert.equal(transfers.getTransfersSnapshot().tasks[0].status, 'completed');
  source.send('snapshot', { tasks: [] });
  assert.deepEqual(transfers.getTransfersSnapshot().tasks, []);
});

test('selections are scoped and a removed local item cannot stay selected', () => {
  selection.syncOnlineSelectionScope('fixture');
  selection.setBatchMode('online', true);
  selection.toggleOnlineSelect('123');
  selection.toggleLocalSelect('201');
  assert.equal(selection.getSelectionSnapshot().localBatchMode, false);
  selection.setBatchMode('local', true);
  selection.syncOnlineSelectionScope('another fixture');
  assert.equal(selection.getSelectionSnapshot().localBatchMode, true);
  assert.equal(selection.getSelectionSnapshot().onlineBatchMode, false);
  assert.equal(selection.getSelectionSnapshot().onlineIds.size, 0);
  selection.pruneLocalSelection(new Set(['202']));
  assert.equal(selection.getSelectionSnapshot().localKeys.size, 0);
});

test('favorites emit a new snapshot and follow the confirmed account', async (t) => {
  const original = { loginStatus: api.loginStatus, logout: api.logout };
  t.after(() => Object.assign(api, original));
  api.loginStatus = async () => ({ logged_in: true, username: 'first' });
  await auth.checkAuthStatus();
  const before = auth.getAuthSnapshot();
  auth.setCachedFavorite('123', true);
  assert.notEqual(auth.getAuthSnapshot(), before);
  api.logout = async () => { throw new Error('fixture failure'); };
  await assert.rejects(auth.logoutAccount());
  assert.equal(auth.getCachedFavorite('123'), true);
  api.loginStatus = async () => ({ logged_in: true, username: 'second' });
  await auth.checkAuthStatus();
  assert.equal(auth.getCachedFavorite('123'), undefined);
});

test('cover batching deduplicates in-flight subscriptions and honours late unsubscribe', async (t) => {
  const original = api.batchLocalCovers;
  let resolveBatch, count = 0, started;
  const start = new Promise((resolve) => { started = resolve; });
  api.batchLocalCovers = () => {
    count++;
    started();
    return new Promise((resolve) => { resolveBatch = resolve; });
  };
  t.after(() => { api.batchLocalCovers = original; covers.invalidateLocalCoverCache('9001'); });
  const received = [];
  const unsubscribe = covers.requestCoverUrl('9001', 'local', (url) => received.push(url));
  await start;
  unsubscribe();
  const second = new Promise((resolve) => covers.requestCoverUrl('9001', 'local', resolve));
  resolveBatch({ covers: { 9001: '/fixture.png' } });
  assert.equal(await second, '/fixture.png');
  assert.deepEqual(received, []);
  assert.equal(count, 1);
  covers.invalidateLocalCoverCache('9001');
  assert.equal(covers.getCachedCoverUrl('9001', 'local'), null);
});

test('route and queue inputs tolerate malformed encodings and canonicalize complete IDs', () => {
  assert.equal(parseHashRoute('#local/%E0%A4%A').param, '%E0%A4%A');
  assert.equal(parseHashRoute('#album/%E0%A4%A').page, 'album');
  const input = parseQueueInput('Jm23 p0004 https://example.test/album/42abc https://example.test/photo/0042?x=1');
  assert.deepEqual(input.valid.map(({ raw }) => raw), ['23', 'p4', 'p42']);
  assert.equal(input.invalid.length, 1);
  assert.equal(formatElapsed(119.9), '2m 00s');
  assert.match(localReaderHref({ album_id: '10', has_zip: true, chapter_prefixes: ['003'] }, '404'),
    /chapter=003/);
});
