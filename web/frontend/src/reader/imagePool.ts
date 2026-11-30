export interface ManagedImageSlot {
  index: number;
  url: string;
  state: 'idle' | 'loading' | 'decoding' | 'ready' | 'error';
  token: number;
  naturalWidth: number;
  naturalHeight: number;
  onReady?: (w: number, h: number) => void;
  onError?: () => void;
}

export interface ImagePoolOptions {
  maxLoadConcurrency?: number;
  maxDecodeConcurrency?: number;
  maxRetainedNeighbors?: number;
  maxPixelBudget?: number;
}

const DEFAULT_MAX_LOAD = 3;
const DEFAULT_MAX_DECODE = 2;
const DEFAULT_MAX_NEIGHBORS = 8;
const DEFAULT_PIXEL_BUDGET = 24_000_000; // 24 Megapixels

/**
 * Manages bounded network fetch concurrency, bounded async `img.decode()` concurrency,
 * and aggressive offscreen `src` eviction so even 5,000-page scroll chapters stay
 * within a strict decoded memory budget (<= ~10 active `img[src]` elements).
 */
export class ReaderImagePool {
  private readonly maxLoad: number;
  private readonly maxDecode: number;
  private readonly maxNeighbors: number;
  private readonly pixelBudget: number;

  private activeLoads = 0;
  private activeDecodes = 0;
  private destroyed = false;

  private readonly elements = new Map<number, HTMLImageElement>();
  private readonly slots = new Map<number, ManagedImageSlot>();
  private loadQueue: Array<{ index: number; priority: number }> = [];
  private decodeQueue: Array<() => void> = [];

  constructor(options: ImagePoolOptions = {}) {
    this.maxLoad = options.maxLoadConcurrency ?? DEFAULT_MAX_LOAD;
    this.maxDecode = options.maxDecodeConcurrency ?? DEFAULT_MAX_DECODE;
    this.maxNeighbors = options.maxRetainedNeighbors ?? DEFAULT_MAX_NEIGHBORS;
    this.pixelBudget = options.maxPixelBudget ?? DEFAULT_PIXEL_BUDGET;
  }

  registerPage(
    index: number,
    url: string,
    imgEl: HTMLImageElement,
    callbacks: { onReady?: (w: number, h: number) => void; onError?: () => void } = {}
  ) {
    this.elements.set(index, imgEl);
    const existing = this.slots.get(index);
    if (existing) {
      existing.url = url;
      existing.onReady = callbacks.onReady;
      existing.onError = callbacks.onError;
      return;
    }
    this.slots.set(index, {
      index,
      url,
      state: 'idle',
      token: 0,
      naturalWidth: 0,
      naturalHeight: 0,
      onReady: callbacks.onReady,
      onError: callbacks.onError,
    });
  }

  retryPage(index: number, priority = 0) {
    const slot = this.slots.get(index);
    const img = this.elements.get(index);
    if (!slot || !img || this.destroyed) return;
    slot.token += 1;
    slot.state = 'idle';
    img.removeAttribute('src');
    this.requestLoad(index, priority);
  }

  requestLoad(index: number, priority: number) {
    if (this.destroyed) return;
    const slot = this.slots.get(index);
    if (!slot) return;
    if (slot.state === 'loading' || slot.state === 'decoding' || slot.state === 'ready') {
      return;
    }
    if (slot.state === 'error') {
      // Errors wait for explicit retryPage() so failed 503s don't spin infinitely
      return;
    }

    const existing = this.loadQueue.find((q) => q.index === index);
    if (existing) {
      existing.priority = Math.min(existing.priority, priority);
    } else {
      this.loadQueue.push({ index, priority });
    }
    this.loadQueue.sort((a, b) => a.priority - b.priority);
    this.pumpLoads();
  }

  syncActiveWindow(visibleIndices: Set<number>, anchorIndex: number, totalPages: number) {
    if (this.destroyed || totalPages <= 0) return;

    // 1. Reprioritize pending queue & schedule visible + nearby pages
    for (const q of this.loadQueue) {
      q.priority = visibleIndices.has(q.index) ? 0 : Math.abs(q.index - anchorIndex) + 1;
    }

    for (const vis of visibleIndices) {
      this.requestLoad(vis, 0);
    }

    const prefetchOffsets = [1, 2, -1, 3, -2, 4];
    for (const offset of prefetchOffsets) {
      const target = anchorIndex + offset;
      if (target >= 0 && target < totalPages && !visibleIndices.has(target)) {
        this.requestLoad(target, Math.abs(offset) + 1);
      }
    }

    // 2. Drop queued loads that are now far away
    this.loadQueue = this.loadQueue.filter(
      (q) => visibleIndices.has(q.index) || Math.abs(q.index - anchorIndex) <= this.maxNeighbors
    );
    this.loadQueue.sort((a, b) => a.priority - b.priority);

    // 3. Evict offscreen decoded/loading images beyond neighbor count or 24MP budget
    const candidates: Array<{ index: number; dist: number; pixels: number }> = [];
    for (const [idx, slot] of this.slots.entries()) {
      const img = this.elements.get(idx);
      const hasSrc = Boolean(img?.getAttribute('src'));
      if (!hasSrc && slot.state === 'idle') continue;
      if (visibleIndices.has(idx)) continue;
      const pixels = Math.max(400_000, (slot.naturalWidth || 800) * (slot.naturalHeight || 1120));
      candidates.push({ index: idx, dist: Math.abs(idx - anchorIndex), pixels });
    }

    candidates.sort((a, b) => a.dist - b.dist);

    let retainedCount = 0;
    let retainedPixels = 0;
    for (const cand of candidates) {
      const withinCount = retainedCount < this.maxNeighbors;
      const withinPixels = retainedPixels + cand.pixels <= this.pixelBudget;
      if (withinCount && withinPixels && cand.dist <= this.maxNeighbors + 2) {
        retainedCount += 1;
        retainedPixels += cand.pixels;
      } else {
        this.evictPage(cand.index);
      }
    }

    this.pumpLoads();
  }

  evictPage(index: number) {
    const slot = this.slots.get(index);
    const img = this.elements.get(index);
    if (!slot) return;

    const wasLoading = slot.state === 'loading';
    slot.token += 1;
    slot.state = 'idle';

    if (img) {
      img.onload = null;
      img.onerror = null;
      img.removeAttribute('src');
    }

    if (wasLoading) {
      this.activeLoads = Math.max(0, this.activeLoads - 1);
    }
  }

  private pumpLoads() {
    if (this.destroyed) return;
    while (this.activeLoads < this.maxLoad && this.loadQueue.length > 0) {
      const next = this.loadQueue.shift()!;
      const slot = this.slots.get(next.index);
      const img = this.elements.get(next.index);
      if (!slot || !img || slot.state !== 'idle') continue;

      this.startSingleLoad(slot, img);
    }
  }

  private startSingleLoad(slot: ManagedImageSlot, img: HTMLImageElement) {
    this.activeLoads += 1;
    slot.state = 'loading';
    const token = ++slot.token;

    img.onload = () => {
      if (this.destroyed || slot.token !== token) return;
      this.activeLoads = Math.max(0, this.activeLoads - 1);
      slot.state = 'decoding';
      this.pumpLoads();
      this.enqueueDecode(slot, img, token);
    };

    img.onerror = () => {
      if (this.destroyed || slot.token !== token) return;
      this.activeLoads = Math.max(0, this.activeLoads - 1);
      slot.state = 'error';
      img.removeAttribute('src');
      slot.onError?.();
      this.pumpLoads();
    };

    img.src = slot.url;
  }

  private enqueueDecode(slot: ManagedImageSlot, img: HTMLImageElement, token: number) {
    const run = () => {
      if (this.destroyed || slot.token !== token) {
        this.pumpDecodes();
        return;
      }
      this.activeDecodes += 1;
      const finish = () => {
        this.activeDecodes = Math.max(0, this.activeDecodes - 1);
        if (!this.destroyed && slot.token === token) {
          slot.naturalWidth = img.naturalWidth || 800;
          slot.naturalHeight = img.naturalHeight || 1120;
          slot.state = 'ready';
          slot.onReady?.(slot.naturalWidth, slot.naturalHeight);
        }
        this.pumpDecodes();
      };

      if (typeof img.decode === 'function') {
        img.decode().then(finish, finish);
      } else {
        finish();
      }
    };

    if (this.activeDecodes < this.maxDecode) {
      run();
    } else {
      this.decodeQueue.push(run);
    }
  }

  private pumpDecodes() {
    if (this.destroyed) return;
    while (this.activeDecodes < this.maxDecode && this.decodeQueue.length > 0) {
      const next = this.decodeQueue.shift()!;
      next();
    }
  }

  destroy() {
    this.destroyed = true;
    this.loadQueue = [];
    this.decodeQueue = [];
    for (const [idx] of this.slots) {
      this.evictPage(idx);
    }
    this.slots.clear();
    this.elements.clear();
  }
}
