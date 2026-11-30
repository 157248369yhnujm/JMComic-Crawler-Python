const { test } = require('node:test');
const assert = require('node:assert/strict');
const { register } = require('../frontend/node_modules/tsx/dist/cjs/api/index.cjs');
register();

const {
  normalizeTagToken,
  filterAlbumsByTags,
  groupTagsForShelf,
  parseTagsFromSearchParams,
  writeTagsToSearchParams,
} = require('../frontend/src/utils/tagLogic.ts');

test('normalizeTagToken applies NFKC normalization, strips # and collapses spaces', () => {
  assert.equal(normalizeTagToken('  #Full　Color#  '), 'full color');
  assert.equal(normalizeTagToken('\u200B純愛'), '純愛');
});

test('filterAlbumsByTags applies strict AND semantics across canonical tags and raw aliases', () => {
  const albums = [
    {
      album_id: '1',
      tags: ['全彩', '纯爱'],
      tag_search: ['full color', '全彩', '纯爱', 'legacy-hidden'],
      tag_details: [],
    },
    {
      album_id: '2',
      tags: ['全彩'],
      tag_search: ['full color', '全彩'],
      tag_details: [],
    },
  ];

  const both = filterAlbumsByTags(albums, ['Full Color', 'legacy-hidden']);
  assert.equal(both.length, 1);
  assert.equal(both[0].album_id, '1');
});

test('groupTagsForShelf promotes frequent tags (count >= 2), collapses rare tags, and expands selected or queried tags', () => {
  const albums = [];
  for (let i = 0; i < 3; i++) {
    albums.push({
      tag_details: [
        { name: '全彩', category: 'theme', hidden: false, aliases: ['全彩', 'Full Color'], count: 3 },
        { name: `罕见${i}`, category: 'theme', hidden: false, aliases: [`罕见${i}`], count: 1 },
      ],
    });
  }

  const defaultGroups = groupTagsForShelf(albums, [], '');
  assert.equal(defaultGroups[0].primary.map((t) => t.name).includes('全彩'), true);
  assert.equal(defaultGroups[0].overflow.length, 3);

  const selectedGroups = groupTagsForShelf(albums, ['罕见1'], '');
  assert.equal(selectedGroups[0].primary.map((t) => t.name).includes('罕见1'), true);

  const searchedGroups = groupTagsForShelf(albums, [], 'full color');
  assert.equal(searchedGroups[0].primary.length, 1);
  assert.equal(searchedGroups[0].primary[0].name, '全彩');
});

test('tag URL serialization uses repeated ?tag= params so comma-containing tags roundtrip and legacy ?tags= still parses', () => {
  const params = writeTagsToSearchParams(new URLSearchParams(), ['A, B', '全彩']);
  assert.deepEqual(params.getAll('tag'), ['A, B', '全彩']);
  assert.deepEqual(parseTagsFromSearchParams(params), ['A, B', '全彩']);

  const legacy = new URLSearchParams('tags=全彩,单行本');
  assert.deepEqual(parseTagsFromSearchParams(legacy), ['全彩', '单行本']);
});
