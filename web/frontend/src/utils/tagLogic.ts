import type { LocalAlbum, TagCategoryKey, TagDetail } from '../types/models';

export const TAG_CATEGORY_ORDER: TagCategoryKey[] = [
  'theme',
  'type',
  'author',
  'group',
  'language',
  'work',
  'character',
  'other',
];

export const DEFAULT_TAG_CATEGORIES: Record<string, string> = {
  theme: '题材',
  type: '作品类型',
  author: '作者',
  group: '汉化组',
  language: '语言',
  work: '原作',
  character: '角色',
  other: '其他 / 自定义',
};

export function normalizeTagToken(value: string): string {
  return String(value || '')
    .normalize('NFKC')
    .replace(/[\u200B-\u200D\uFEFF]/g, '')
    .trim()
    .replace(/^#+|#+$/g, '')
    .replace(/\s+/g, ' ')
    .trim()
    .toLowerCase();
}

export function buildAlbumTagSet(album: Pick<LocalAlbum, 'tags' | 'tag_search' | 'tag_details'>): Set<string> {
  const set = new Set<string>();
  for (const t of album.tags || []) {
    const n = normalizeTagToken(t);
    if (n) set.add(n);
  }
  for (const t of album.tag_search || []) {
    const n = normalizeTagToken(t);
    if (n) set.add(n);
  }
  for (const d of album.tag_details || []) {
    const n = normalizeTagToken(d.name);
    if (n) set.add(n);
    for (const a of d.aliases || []) {
      const na = normalizeTagToken(a);
      if (na) set.add(na);
    }
  }
  return set;
}

export function filterAlbumsByTags<T extends Pick<LocalAlbum, 'tags' | 'tag_search' | 'tag_details'>>(
  albums: T[],
  selectedTags: string[],
  preindexedSets?: WeakMap<object, Set<string>>
): T[] {
  const normalizedSelected = selectedTags.map(normalizeTagToken).filter(Boolean);
  if (normalizedSelected.length === 0) return albums;

  return albums.filter((album) => {
    let tagSet = preindexedSets?.get(album);
    if (!tagSet) {
      tagSet = buildAlbumTagSet(album);
      preindexedSets?.set(album, tagSet);
    }
    for (const target of normalizedSelected) {
      if (!tagSet.has(target)) return false;
    }
    return true;
  });
}

export interface TagCategoryGroup {
  category: string;
  label: string;
  primary: TagDetail[];
  overflow: TagDetail[];
  totalCount: number;
}

export function groupTagsForShelf(
  albums: Pick<LocalAlbum, 'tag_details'>[],
  selectedTags: string[],
  browseQuery: string,
  categoriesMap: Record<string, string> = DEFAULT_TAG_CATEGORIES
): TagCategoryGroup[] {
  const tagMap = new Map<string, TagDetail>();

  for (const album of albums) {
    const seenInAlbum = new Set<string>();
    for (const detail of album.tag_details || []) {
      if (detail.hidden) continue;
      if (seenInAlbum.has(detail.name)) continue;
      seenInAlbum.add(detail.name);

      const existing = tagMap.get(detail.name);
      if (!existing) {
        tagMap.set(detail.name, {
          name: detail.name,
          category: detail.category || 'other',
          hidden: false,
          aliases: detail.aliases ? [...detail.aliases] : [detail.name],
          count: 1,
        });
      } else {
        existing.count += 1;
      }
    }
  }

  const selectedNorm = new Set(selectedTags.map(normalizeTagToken).filter(Boolean));
  // Ensure selected tags that might be rare or hidden still appear as chips
  for (const raw of selectedTags) {
    const norm = normalizeTagToken(raw);
    if (!norm) continue;
    let found = false;
    for (const d of tagMap.values()) {
      if (normalizeTagToken(d.name) === norm || (d.aliases || []).some((a) => normalizeTagToken(a) === norm)) {
        found = true;
        break;
      }
    }
    if (!found) {
      tagMap.set(raw, {
        name: raw,
        category: 'other',
        hidden: false,
        aliases: [raw],
        count: 0,
      });
    }
  }

  const qNorm = normalizeTagToken(browseQuery);
  const byCategory = new Map<string, TagDetail[]>();

  for (const tag of tagMap.values()) {
    if (qNorm) {
      const matchesName = normalizeTagToken(tag.name).includes(qNorm);
      const matchesAlias = (tag.aliases || []).some((a) => normalizeTagToken(a).includes(qNorm));
      const isSelected = selectedNorm.has(normalizeTagToken(tag.name)) ||
        (tag.aliases || []).some((alias) => selectedNorm.has(normalizeTagToken(alias)));
      if (!matchesName && !matchesAlias && !isSelected) continue;
    }

    const cat = TAG_CATEGORY_ORDER.includes(tag.category as TagCategoryKey) ? tag.category : 'other';
    const list = byCategory.get(cat) || [];
    list.push(tag);
    byCategory.set(cat, list);
  }

  const groups: TagCategoryGroup[] = [];
  const orderedCats = [
    ...TAG_CATEGORY_ORDER,
    ...[...byCategory.keys()].filter((k) => !TAG_CATEGORY_ORDER.includes(k as TagCategoryKey)),
  ];

  for (const cat of orderedCats) {
    const list = byCategory.get(cat);
    if (!list || list.length === 0) continue;

    list.sort((a, b) => b.count - a.count || a.name.localeCompare(b.name, 'zh-CN'));

    if (qNorm) {
      groups.push({
        category: cat,
        label: categoriesMap[cat] || cat,
        primary: list,
        overflow: [],
        totalCount: list.length,
      });
      continue;
    }

    const primary: TagDetail[] = [];
    const overflow: TagDetail[] = [];

    for (const item of list) {
      const isSelected = selectedNorm.has(normalizeTagToken(item.name)) ||
        (item.aliases || []).some((alias) => selectedNorm.has(normalizeTagToken(alias)));
      if (isSelected || (item.count >= 2 && primary.length < 8)) {
        primary.push(item);
      } else {
        overflow.push(item);
      }
    }

    // If no tag had count >= 2, surface up to 6 so small shelves aren't blank
    if (primary.length === 0 && overflow.length > 0) {
      primary.push(...overflow.splice(0, 6));
    }

    groups.push({
      category: cat,
      label: categoriesMap[cat] || cat,
      primary,
      overflow,
      totalCount: list.length,
    });
  }

  return groups;
}

export function parseTagsFromSearchParams(params: URLSearchParams): string[] {
  const repeated = params
    .getAll('tag')
    .map((t) => t.trim())
    .filter(Boolean);
  if (repeated.length > 0) {
    return Array.from(new Set(repeated));
  }
  const legacy = params.get('tags');
  if (legacy) {
    return Array.from(
      new Set(
        legacy
          .split(',')
          .map((t) => t.trim())
          .filter(Boolean)
      )
    );
  }
  return [];
}

export function writeTagsToSearchParams(params: URLSearchParams, tags: string[]): URLSearchParams {
  const next = new URLSearchParams(params);
  next.delete('tag');
  next.delete('tags');
  const seen = new Set<string>();
  for (const t of tags) {
    const clean = t.trim();
    if (!clean || seen.has(clean)) continue;
    seen.add(clean);
    next.append('tag', clean);
  }
  return next;
}
