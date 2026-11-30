const { test } = require('node:test');
const assert = require('node:assert/strict');
const { register } = require('../frontend/node_modules/tsx/dist/cjs/api/index.cjs');
register();

// Minimal localStorage stub for Node unit testing
const storageMap = new Map();
global.localStorage = {
  getItem: (k) => (storageMap.has(k) ? storageMap.get(k) : null),
  setItem: (k, v) => storageMap.set(k, String(v)),
  removeItem: (k) => storageMap.delete(k),
  clear: () => storageMap.clear(),
};

const {
  writeBookmark,
  readBookmark,
  getUnifiedBookmark,
  recordRecentReading,
  readRecentReadings,
} = require('../frontend/src/stores/bookmarkStore.ts');
const { parseHashRoute } = require('../frontend/src/stores/routerStore.ts');

test('unified bookmarks resolve the newest progress across online and local ZIP keys', () => {
  storageMap.clear();
  writeBookmark('123', { photoId: '1231', curPg: 12, totalPg: 40, updatedAt: 1000 });
  writeBookmark('local_zip:123', { chapter: '001', curPg: 28, totalPg: 40, updatedAt: 2000 });

  const best = getUnifiedBookmark({ albumId: '123' });
  assert.ok(best);
  assert.equal(best.curPg, 28);
  assert.equal(best.sourceKey, 'local_zip:123');
});

test('writeBookmark mirrors progress across companion keys so downloaded books inherit online progress', () => {
  storageMap.clear();
  writeBookmark('125', { photoId: '1251', curPg: 7, totalPg: 20, updatedAt: 5000 }, ['local_zip:125']);
  assert.equal(readBookmark('125').curPg, 7);
  assert.equal(readBookmark('local_zip:125').curPg, 7);
});

test('recordRecentReading deduplicates by id and keeps newest entries first', () => {
  storageMap.clear();
  recordRecentReading({
    key: '100',
    id: '100',
    title: 'First Book',
    href: '#reader?title=100',
    curPg: 1,
    totalPg: 10,
  });
  recordRecentReading({
    key: '200',
    id: '200',
    title: 'Second Book',
    href: '#reader?title=200',
    curPg: 4,
    totalPg: 20,
  });
  recordRecentReading({
    key: 'local_zip:100',
    id: '100',
    title: 'First Book',
    href: '#reader?dir=zip:100',
    curPg: 5,
    totalPg: 10,
  });

  const list = readRecentReadings();
  assert.equal(list.length, 2);
  assert.equal(list[0].id, '100');
  assert.equal(list[0].curPg, 5);
});

test('parseHashRoute parses album, local-detail, reader, and tag queries cleanly', () => {
  assert.equal(parseHashRoute('').page, 'home');
  const albumRoute = parseHashRoute('#album/456?source=favorites&folder_id=7');
  assert.equal(albumRoute.page, 'album');
  assert.equal(albumRoute.param, '456');
  assert.equal(albumRoute.query.get('folder_id'), '7');

  const localDetail = parseHashRoute('#local/202');
  assert.equal(localDetail.page, 'local-detail');
  assert.equal(localDetail.param, '202');

  const reader = parseHashRoute('#reader?dir=zip%3A202&chapter=002');
  assert.equal(reader.page, 'reader');
  assert.equal(reader.query.get('dir'), 'zip:202');
  assert.equal(reader.query.get('chapter'), '002');
});
