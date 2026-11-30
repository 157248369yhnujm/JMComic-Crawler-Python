const MAX_ENTRIES = 48;
const cache = new Map<string, { value: unknown; ts: number }>();

export function getViewCache<T>(key: string, maxAgeMs = 5 * 60_000): T | null {
  const entry = cache.get(key);
  if (!entry) return null;
  if (Date.now() - entry.ts > maxAgeMs) {
    cache.delete(key);
    return null;
  }
  // Refresh LRU order
  cache.delete(key);
  cache.set(key, entry);
  return entry.value as T;
}

export function setViewCache<T>(key: string, value: T): void {
  if (cache.has(key)) cache.delete(key);
  cache.set(key, { value, ts: Date.now() });
  if (cache.size > MAX_ENTRIES) {
    const oldest = cache.keys().next().value;
    if (oldest !== undefined) cache.delete(oldest);
  }
}

export function invalidateViewCache(prefix: string): void {
  for (const k of Array.from(cache.keys())) {
    if (k.startsWith(prefix)) cache.delete(k);
  }
}
