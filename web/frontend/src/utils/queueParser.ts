export interface ParsedQueueToken {
  raw: string;
  kind: 'album' | 'photo';
  id: string;
}

export interface ParsedQueueBatch {
  valid: ParsedQueueToken[];
  invalid: string[];
  duplicateCount: number;
}

/**
 * Parses whitespace/comma/newline separated tokens:
 * - "123456" / "JM123456" / "jm123456" -> album 123456
 * - "p123456" / "P123456" -> photo 123456
 * - Full URLs containing /album/<id> or /photo/<id>
 */
export function parseQueueInput(rawText: string): ParsedQueueBatch {
  const tokens = rawText
    .split(/[\s,，;；、]+/)
    .map((t) => t.trim())
    .filter(Boolean);

  const seen = new Set<string>();
  const valid: ParsedQueueToken[] = [];
  const invalid: string[] = [];
  let duplicateCount = 0;

  for (const token of tokens) {
    let kind: 'album' | 'photo' | null = null;
    let id = '';

    const photoUrlMatch = token.match(/\/photo\/0*([1-9]\d*)(?:[/?#]|$)/i);
    const albumUrlMatch = token.match(/\/album\/0*([1-9]\d*)(?:[/?#]|$)/i);
    const photoPrefixMatch = token.match(/^p0*([1-9]\d*)$/i);
    const jmPrefixMatch = token.match(/^(?:jm)?0*([1-9]\d*)$/i);

    if (photoUrlMatch) {
      kind = 'photo';
      id = photoUrlMatch[1];
    } else if (albumUrlMatch) {
      kind = 'album';
      id = albumUrlMatch[1];
    } else if (photoPrefixMatch) {
      kind = 'photo';
      id = photoPrefixMatch[1];
    } else if (jmPrefixMatch) {
      kind = 'album';
      id = jmPrefixMatch[1];
    }

    if (!kind || !id) {
      invalid.push(token);
      continue;
    }

    const dedupKey = `${kind}:${id}`;
    if (seen.has(dedupKey)) {
      duplicateCount += 1;
      continue;
    }
    seen.add(dedupKey);
    valid.push({ raw: kind === 'photo' ? `p${id}` : id, kind, id });
  }

  return { valid, invalid, duplicateCount };
}

export interface QueueDispatchSummary {
  added: number;
  skipped: number;
  failedTokens: string[];
  message: string;
}

export async function dispatchQueueTokens(
  rawInput: string,
  handlers: {
    startAlbumDownload: (id: string) => Promise<{ task_id?: string | null; skipped?: boolean }>;
    startPhotoDownload: (id: string) => Promise<{ task_id?: string }>;
  },
  concurrency = 4
): Promise<QueueDispatchSummary> {
  const { valid, invalid, duplicateCount } = parseQueueInput(rawInput);

  if (valid.length === 0) {
    return {
      added: 0,
      skipped: duplicateCount,
      failedTokens: invalid,
      message: invalid.length > 0 ? '编号格式无效，请输入正整数 ID 或 p章节编号' : '请输入作品 ID 或章节 pID',
    };
  }

  let added = 0;
  let skipped = duplicateCount;
  const failedTokens: string[] = [...invalid];
  let cursor = 0;

  async function worker() {
    while (cursor < valid.length) {
      const idx = cursor++;
      const item = valid[idx];
      try {
        if (item.kind === 'photo') {
          await handlers.startPhotoDownload(item.id);
          added += 1;
        } else {
          const res = await handlers.startAlbumDownload(item.id);
          if (res && res.skipped) {
            skipped += 1;
          } else {
            added += 1;
          }
        }
      } catch {
        failedTokens.push(item.raw);
      }
    }
  }

  const workers = Array.from({ length: Math.min(concurrency, valid.length) }, () => worker());
  await Promise.all(workers);

  const parts: string[] = [];
  parts.push(`已加入 ${added} 个`);
  if (skipped > 0) parts.push(`跳过 ${skipped} 个`);
  if (failedTokens.length > 0) parts.push(`失败 ${failedTokens.length} 个`);

  return {
    added,
    skipped,
    failedTokens,
    message: parts.join('，'),
  };
}
