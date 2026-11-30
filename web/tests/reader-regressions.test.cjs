const { test } = require('node:test');
const assert = require('node:assert/strict');
const { register } = require('../frontend/node_modules/tsx/dist/cjs/api/index.cjs');
register();

const {
  computeSinglePageGeometry,
  computeScrollCrossSize,
  computeScrollPageGeometry,
  computeSpreadGroups,
  findSpreadIndexForPage,
  normalizeReadingWidth,
  orderSpreadVisualPages,
} = require('../frontend/src/reader/geometry.ts');
const { createScrollMotion } = require('../frontend/src/reader/scrollPhysics.ts');
const { ReaderImagePool } = require('../frontend/src/reader/imagePool.ts');

test('single page geometry computes contain, width, height, full, rotation, and zoom accurately', () => {
  const contain = computeSinglePageGeometry({
    naturalWidth: 1000,
    naturalHeight: 1500,
    viewportWidth: 1200,
    viewportHeight: 900,
    fit: 'contain',
    rotation: 0,
  });
  assert.equal(contain.outerHeight, 900);
  assert.equal(contain.outerWidth, 600);

  const rotated = computeSinglePageGeometry({
    naturalWidth: 1000,
    naturalHeight: 1500,
    viewportWidth: 1200,
    viewportHeight: 900,
    fit: 'contain',
    rotation: 90,
  });
  assert.equal(rotated.sideways, true);
  assert.equal(rotated.outerWidth, 1200);
  assert.equal(rotated.outerHeight, 800);
  assert.equal(rotated.imgWidth, 800);
  assert.equal(rotated.imgHeight, 1200);

  const zoomed = computeSinglePageGeometry({
    naturalWidth: 1000,
    naturalHeight: 1500,
    viewportWidth: 1200,
    viewportHeight: 900,
    fit: 'contain',
    rotation: 0,
    zoom: 2,
  });
  assert.equal(zoomed.outerHeight, 1800);
  assert.equal(zoomed.outerWidth, 1200);
});

test('spread groups respect coverOffset, auto-solo wide landscape spreads, and RTL visual ordering', () => {
  const withCover = computeSpreadGroups(6, true, new Set([3]));
  assert.deepEqual(
    withCover.map((g) => g.pages),
    [[0], [1, 2], [3], [4, 5]]
  );
  assert.equal(findSpreadIndexForPage(withCover, 2), 1);
  assert.equal(findSpreadIndexForPage(withCover, 3), 2);

  const noCover = computeSpreadGroups(4, false);
  assert.deepEqual(
    noCover.map((g) => g.pages),
    [
      [0, 1],
      [2, 3],
    ]
  );

  assert.deepEqual(orderSpreadVisualPages([1, 2], 'ltr'), [1, 2]);
  assert.deepEqual(orderSpreadVisualPages([1, 2], 'rtl'), [2, 1]);
  assert.deepEqual(orderSpreadVisualPages([0], 'rtl'), [0]);
});

test('scroll width clamps to [40, 200] and computes rotated page dimensions cleanly', () => {
  assert.equal(normalizeReadingWidth(10), 40);
  assert.equal(normalizeReadingWidth(999), 200);
  assert.equal(normalizeReadingWidth('invalid'), 100);

  const cross = computeScrollCrossSize(1000, 100);
  assert.equal(cross, 976);
  const box = computeScrollPageGeometry({
    naturalWidth: 800,
    naturalHeight: 1200,
    crossSize: 800,
    rotation: 0,
  });
  assert.equal(box.outerWidth, 800);
  assert.equal(box.outerHeight, 1200);
});

test('scroll physics short tap travels 20% viewport, caps rapid taps at 60%, and shifts anchor cleanly', () => {
  let now = 0;
  let pos = 0;
  const frames = [];
  const motion = createScrollMotion({
    now: () => now,
    requestFrame: (cb) => {
      frames.push(cb);
      return frames.length;
    },
    cancelFrame: () => {},
    getPosition: () => pos,
    setPosition: (p) => {
      pos = p;
    },
    getViewportSize: () => 1000,
    getMaxPosition: () => 5000,
  });

  motion.press(1);
  now = 220;
  frames.shift()(now);
  assert.equal(Math.round(pos), 200);

  // Rapid taps cap pending target within 60% of viewport (600px from 200 -> 800)
  for (let i = 0; i < 6; i++) motion.press(1);
  now += 220;
  while (frames.length) frames.shift()(now);
  assert.equal(Math.round(pos), 800);

  // Shift anchor preserves travel offset
  motion.press(1);
  motion.shift(120);
  now += 220;
  while (frames.length) frames.shift()(now);
  assert.equal(Math.round(pos), 1120);
  motion.stop();
});

test('ReaderImagePool bounds load concurrency to 3 and evicts far offscreen images', () => {
  const pool = new ReaderImagePool({
    maxLoadConcurrency: 3,
    maxDecodeConcurrency: 2,
    maxRetainedNeighbors: 4,
    maxPixelBudget: 24_000_000,
  });

  const fakeImgs = [];
  for (let i = 0; i < 30; i++) {
    const el = {
      _src: null,
      naturalWidth: 800,
      naturalHeight: 1200,
      onload: null,
      onerror: null,
      get src() {
        return this._src;
      },
      set src(v) {
        this._src = v;
      },
      getAttribute(attr) {
        return attr === 'src' ? this._src : null;
      },
      removeAttribute(attr) {
        if (attr === 'src') this._src = null;
      },
      decode: () => Promise.resolve(),
    };
    fakeImgs.push(el);
    pool.registerPage(i, `/img/${i}`, el);
  }

  pool.syncActiveWindow(new Set([0]), 0, 30);
  const activeCountInitial = fakeImgs.filter((img) => img.getAttribute('src')).length;
  assert.equal(activeCountInitial, 3);

  // Complete initial 3 loads
  for (const img of fakeImgs) {
    if (img.getAttribute('src') && img.onload) img.onload();
  }

  // Jump far away to page 25 -> page 0 must be evicted
  pool.syncActiveWindow(new Set([25]), 25, 30);
  assert.equal(fakeImgs[0].getAttribute('src'), null);
  pool.destroy();
});
