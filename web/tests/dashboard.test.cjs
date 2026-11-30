const { test } = require('node:test');
const assert = require('node:assert/strict');
const { register } = require('../frontend/node_modules/tsx/dist/cjs/api/index.cjs');
register();

const { parseQueueInput, dispatchQueueTokens } = require('../frontend/src/utils/queueParser.ts');

test('parseQueueInput handles plain IDs, JM prefixes, p-chapters, URLs, duplicates, and invalid tokens', () => {
  const parsed = parseQueueInput(
    'JM00123, 123 p456 https://18comic.vip/album/789/foo https://18comic.vip/photo/321 badToken'
  );
  assert.deepEqual(parsed.valid, [
    { raw: '123', kind: 'album', id: '123' },
    { raw: 'p456', kind: 'photo', id: '456' },
    { raw: '789', kind: 'album', id: '789' },
    { raw: 'p321', kind: 'photo', id: '321' },
  ]);
  assert.equal(parsed.duplicateCount, 1);
  assert.deepEqual(parsed.invalid, ['badToken']);
});

test('dispatchQueueTokens deduplicates, counts skipped local books, and preserves failed tokens for retry', async () => {
  const albumsCalled = [];
  const photosCalled = [];
  const summary = await dispatchQueueTokens('101 101 202 p303 404', {
    startAlbumDownload: async (id) => {
      albumsCalled.push(id);
      if (id === '202') return { task_id: null, skipped: true };
      if (id === '404') throw new Error('network error');
      return { task_id: 't1', skipped: false };
    },
    startPhotoDownload: async (id) => {
      photosCalled.push(id);
      return { task_id: 't2' };
    },
  });

  assert.deepEqual(albumsCalled.sort(), ['101', '202', '404']);
  assert.deepEqual(photosCalled, ['303']);
  assert.equal(summary.added, 2);
  assert.equal(summary.skipped, 2); // 1 duplicate '101' + 1 local skipped '202'
  assert.deepEqual(summary.failedTokens, ['404']);
  assert.match(summary.message, /已加入 2 个/);
  assert.match(summary.message, /跳过 2 个/);
  assert.match(summary.message, /失败 1 个/);
});
