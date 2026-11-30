const { test } = require('node:test');
const assert = require('node:assert/strict');
const { register } = require('../frontend/node_modules/tsx/dist/cjs/api/index.cjs');
register();

const { request, ApiError } = require('../frontend/src/api/client.ts');
const {
  countActiveTasks,
  isTaskActive,
  refreshDownloads,
  getTransfersSnapshot,
} = require('../frontend/src/stores/transferStore.ts');

test('custom headers retain JSON content type and timeout stays out of fetch options', async () => {
  const origFetch = global.fetch;
  let capturedOptions;
  global.fetch = async (_url, opts) => {
    capturedOptions = opts;
    return { ok: true, status: 200, json: async () => ({ success: true, data: 42 }) };
  };
  try {
    const val = await request('/test', { headers: { 'X-Test': 'yes' }, timeout: 250 });
    assert.equal(val, 42);
    assert.equal(capturedOptions.headers['Content-Type'], 'application/json');
    assert.equal(capturedOptions.headers['X-Test'], 'yes');
    assert.equal(capturedOptions.timeout, undefined);
  } finally {
    global.fetch = origFetch;
  }
});

test('HTTP errors cannot be mistaken for successful payloads', async () => {
  const origFetch = global.fetch;
  global.fetch = async () => ({
    ok: false,
    status: 500,
    json: async () => ({ success: true }),
  });
  try {
    await assert.rejects(
      request('/test'),
      (err) => err instanceof ApiError && err.httpStatus === 500
    );
  } finally {
    global.fetch = origFetch;
  }
});

test('timeout still works when caller supplies an abort signal', async () => {
  const origFetch = global.fetch;
  global.fetch = (_url, opts) =>
    new Promise((_resolve, reject) => {
      opts.signal.addEventListener('abort', () => {
        const e = new Error('abort');
        e.name = 'AbortError';
        reject(e);
      });
    });
  try {
    await assert.rejects(
      request('/test', { timeout: 10, signal: new AbortController().signal }),
      (err) => err instanceof ApiError && err.code === 'TIMEOUT'
    );
  } finally {
    global.fetch = origFetch;
  }
});

test('caller abort is classified as ABORTED rather than TIMEOUT', async () => {
  const origFetch = global.fetch;
  global.fetch = (_url, opts) =>
    new Promise((_resolve, reject) => {
      opts.signal.addEventListener('abort', () => {
        const e = new Error('abort');
        e.name = 'AbortError';
        reject(e);
      });
    });
  try {
    const ac = new AbortController();
    const pending = request('/test', { timeout: 5000, signal: ac.signal });
    ac.abort();
    await assert.rejects(pending, (err) => err instanceof ApiError && err.code === 'ABORTED');
  } finally {
    global.fetch = origFetch;
  }
});

test('countActiveTasks counts pending, queued, and running tasks only', () => {
  assert.equal(isTaskActive('queued'), true);
  assert.equal(isTaskActive('running'), true);
  assert.equal(isTaskActive('completed'), false);
  const count = countActiveTasks([
    { task_id: '1', type: 'album', jm_id: '1', status: 'pending' },
    { task_id: '2', type: 'album', jm_id: '2', status: 'queued' },
    { task_id: '3', type: 'album', jm_id: '3', status: 'running' },
    { task_id: '4', type: 'album', jm_id: '4', status: 'completed' },
    { task_id: '5', type: 'album', jm_id: '5', status: 'failed' },
  ]);
  assert.equal(count, 3);
});

test('delayed download-list response cannot overwrite a newer snapshot', async () => {
  const origFetch = global.fetch;
  const resolvers = [];
  global.fetch = () =>
    new Promise((resolve) => {
      resolvers.push(resolve);
    });
  try {
    const oldReq = refreshDownloads();
    const newReq = refreshDownloads();

    resolvers[1]({
      ok: true,
      status: 200,
      json: async () => ({ success: true, data: { tasks: [], active_count: 0 } }),
    });
    await newReq;
    assert.equal(getTransfersSnapshot().activeCount, 0);

    resolvers[0]({
      ok: true,
      status: 200,
      json: async () => ({
        success: true,
        data: {
          tasks: [{ task_id: 'stale', type: 'album', jm_id: '99', status: 'queued' }],
          active_count: 1,
        },
      }),
    });
    await oldReq;
    assert.equal(getTransfersSnapshot().activeCount, 0);
    assert.equal(getTransfersSnapshot().tasks.length, 0);
  } finally {
    global.fetch = origFetch;
  }
});
