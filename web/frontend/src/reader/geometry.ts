import type { ReaderDirection, ReaderFitMode, ReaderRotation } from '../types/models';

export interface PageBoxGeometry {
  outerWidth: number;
  outerHeight: number;
  imgWidth: number;
  imgHeight: number;
  sideways: boolean;
}

export function normalizeReadingWidth(value: unknown): number {
  const n = Number(value);
  if (!Number.isFinite(n)) return 100;
  return Math.min(200, Math.max(40, Math.round(n)));
}

export function computeSinglePageGeometry(params: {
  naturalWidth: number;
  naturalHeight: number;
  viewportWidth: number;
  viewportHeight: number;
  fit: ReaderFitMode;
  rotation: ReaderRotation;
  zoom?: number;
}): PageBoxGeometry {
  const nw = Math.max(1, params.naturalWidth || 800);
  const nh = Math.max(1, params.naturalHeight || 1120);
  const vw = Math.max(1, params.viewportWidth || 1024);
  const vh = Math.max(1, params.viewportHeight || 768);
  const sideways = params.rotation === 90 || params.rotation === 270;
  const zoom = Math.max(0.5, Math.min(4, params.zoom ?? 1));

  // Effective oriented dimensions prior to scaling
  const orientedW = sideways ? nh : nw;
  const orientedH = sideways ? nw : nh;

  let scale = 1;
  switch (params.fit) {
    case 'contain':
      scale = Math.min(vw / orientedW, vh / orientedH);
      break;
    case 'width':
      scale = vw / orientedW;
      break;
    case 'height':
      scale = vh / orientedH;
      break;
    case 'full':
      scale = 1;
      break;
  }

  scale *= zoom;

  const outerWidth = Math.max(1, Math.round(orientedW * scale));
  const outerHeight = Math.max(1, Math.round(orientedH * scale));
  const imgWidth = sideways ? outerHeight : outerWidth;
  const imgHeight = sideways ? outerWidth : outerHeight;

  return {
    outerWidth,
    outerHeight,
    imgWidth,
    imgHeight,
    sideways,
  };
}

export function computeScrollCrossSize(
  viewportCrossAxis: number,
  readingWidthPercent: number
): number {
  const pct = normalizeReadingWidth(readingWidthPercent);
  const base = Math.min(1100, Math.max(200, viewportCrossAxis - 24));
  return Math.max(160, Math.min(Math.max(160, viewportCrossAxis), Math.round((base * pct) / 100)));
}

export function computeScrollPageGeometry(params: {
  naturalWidth: number;
  naturalHeight: number;
  crossSize: number;
  rotation: ReaderRotation;
}): PageBoxGeometry {
  const nw = Math.max(1, params.naturalWidth || 800);
  const nh = Math.max(1, params.naturalHeight || 1120);
  const sideways = params.rotation === 90 || params.rotation === 270;

  if (!sideways) {
    // Vertical scroll: cross axis is width
    const outerWidth = Math.max(1, Math.round(params.crossSize));
    const outerHeight = Math.max(1, Math.round((outerWidth * nh) / nw));
    return {
      outerWidth,
      outerHeight,
      imgWidth: outerWidth,
      imgHeight: outerHeight,
      sideways: false,
    };
  }

  // Horizontal scroll (90° or 270°): cross axis is height; orientedW = nh, orientedH = nw
  const outerHeight = Math.max(1, Math.round(params.crossSize));
  const outerWidth = Math.max(1, Math.round((outerHeight * nh) / nw));
  return {
    outerWidth,
    outerHeight,
    imgWidth: outerHeight,
    imgHeight: outerWidth,
    sideways: true,
  };
}

export interface SpreadGroup {
  pages: [number] | [number, number];
  startPage: number;
  endPage: number;
  isDouble: boolean;
}

/**
 * Groups pages into monograph spreads:
 * - If `coverOffset` is true, page 0 stands alone as cover, pairing [1,2], [3,4], ...
 * - Any page in `widePages` (landscape spread where width > height * 1.15) stands alone,
 *   and prevents splitting a double-truck spread across two pairs.
 */
export function computeSpreadGroups(
  totalPages: number,
  coverOffset: boolean,
  widePages: ReadonlySet<number> = new Set()
): SpreadGroup[] {
  const groups: SpreadGroup[] = [];
  if (totalPages <= 0) return groups;

  let i = 0;
  if (coverOffset && totalPages > 0) {
    groups.push({ pages: [0], startPage: 0, endPage: 0, isDouble: false });
    i = 1;
  }

  while (i < totalPages) {
    if (widePages.has(i) || i + 1 >= totalPages || widePages.has(i + 1)) {
      groups.push({ pages: [i], startPage: i, endPage: i, isDouble: false });
      i += 1;
    } else {
      groups.push({
        pages: [i, i + 1],
        startPage: i,
        endPage: i + 1,
        isDouble: true,
      });
      i += 2;
    }
  }

  return groups;
}

export function findSpreadIndexForPage(groups: SpreadGroup[], pageIndex: number): number {
  if (groups.length === 0) return 0;
  const clamped = Math.max(0, pageIndex);
  for (let i = 0; i < groups.length; i++) {
    const g = groups[i];
    if (clamped >= g.startPage && clamped <= g.endPage) return i;
  }
  return groups.length - 1;
}

/**
 * Orders a spread's pages from left-to-right on screen:
 * - LTR: [p0, p1] (earlier page on left, next page on right)
 * - RTL (Japanese tankobon): [p1, p0] (earlier page on right, next page on left)
 */
export function orderSpreadVisualPages(
  pages: [number] | [number, number],
  direction: ReaderDirection
): number[] {
  if (pages.length === 1) return [pages[0]];
  return direction === 'rtl' ? [pages[1], pages[0]] : [pages[0], pages[1]];
}
