import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowLeft,
  BookOpen,
  Columns2,
  Download,
  ExternalLink,
  List,
  Maximize2,
  MoreHorizontal,
  RefreshCw,
  RotateCcw,
  RotateCw,
  ScrollText,
  Shuffle,
  SlidersHorizontal,
  Trash2,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import { api, ApiError } from '../api/client';
import {
  getUnifiedBookmark,
  readBookmark,
  recordRecentReading,
  writeBookmark,
} from '../stores/bookmarkStore';
import { deleteLocalBooks } from '../stores/libraryStore';
import { navigate, navigateBackFromOverlay } from '../stores/routerStore';
import {
  setReaderCanvasMode,
  setReaderThemeActive,
  useTheme,
} from '../stores/themeStore';
import { showToast, useToasts } from '../stores/toastStore';
import { refreshDownloads } from '../stores/transferStore';
import type {
  EpisodeItem,
  ReaderCanvasMode,
  ReaderDirection,
  ReaderFitMode,
  ReaderRotation,
  ReaderViewMode,
} from '../types/models';
import { formatChapterLabel } from '../utils/format';
import {
  computeScrollCrossSize,
  computeScrollPageGeometry,
  computeSinglePageGeometry,
  computeSpreadGroups,
  findSpreadIndexForPage,
  normalizeReadingWidth,
  orderSpreadVisualPages,
} from './geometry';
import { ReaderImagePool } from './imagePool';
import { pickRandomReadableWork } from './randomNext';
import { createScrollMotion, type ScrollMotionController } from './scrollPhysics';
import { formatReaderShortcut, getReaderShortcut, readerShortcutGroups, type ReaderShortcutAction } from './shortcuts';

declare global {
  interface Window {
    __readerScrollObs?: IntersectionObserver | null;
    __readerCleanup?: (() => void) | null;
  }
}

const GLOBAL_READER_SETTINGS_KEY = 'jmreader2_set_';
const HAIRLINE_KEY = 'jmreader2_hairline';

const HUD_OPEN_HIDE_DELAY_MS = 2200;
const HUD_LEAVE_HIDE_DELAY_MS = 850;
const HUD_TOP_HOTZONE_PX = 80;
const HUD_BOTTOM_HOTZONE_PX = 96;
const HUD_SCROLL_HIDE_DELTA_PX = 48;
const CURSOR_HIDE_DELAY_MS = 2000;

const VIEW_MODES: ReaderViewMode[] = ['page', 'spread', 'scroll'];
const VIEW_MODE_LABELS: Record<ReaderViewMode, string> = {
  page: '单页精读模式',
  spread: '双页画册模式',
  scroll: '连续卷轴模式',
};
const FIT_MODES: { id: ReaderFitMode; label: string; key: string }[] = [
  { id: 'contain', label: '适合', key: '4' },
  { id: 'width', label: '适宽', key: '5' },
  { id: 'height', label: '适高', key: '6' },
  { id: 'full', label: '1:1', key: '7' },
];
const CANVAS_OPTIONS: { id: ReaderCanvasMode; label: string; color: string }[] = [
  { id: 'auto', label: '随主题', color: '' },
  { id: 'oled', label: '纯黑 OLED', color: '#000000' },
  { id: 'ink', label: '墨夜画廊', color: '#0a0a0b' },
  { id: 'warm', label: '暖炭乌木', color: '#191816' },
  { id: 'paper', label: '和纸原色', color: '#f2efe9' },
];
const NAVIGATION_DIRECTIONS = {
  left: -1,
  right: 1,
  back: -1,
  forward: 1,
  scrollBack: -1,
  scrollForward: 1,
  backSpace: -1,
  forwardSpace: 1,
} as const satisfies Partial<Record<ReaderShortcutAction, 1 | -1>>;

type ReaderNavigationAction = keyof typeof NAVIGATION_DIRECTIONS;

function isReaderNavigationAction(action: ReaderShortcutAction): action is ReaderNavigationAction {
  return action in NAVIGATION_DIRECTIONS;
}

interface GlobalReaderPrefs {
  vmode: ReaderViewMode;
  fit: ReaderFitMode;
  rot: ReaderRotation;
  readingWidth: number;
  direction: ReaderDirection;
  coverOffset: boolean;
  showScrollPageGaps: boolean;
  autoHideHud: boolean;
}

function loadGlobalReaderPrefs(): GlobalReaderPrefs {
  try {
    const raw = localStorage.getItem(GLOBAL_READER_SETTINGS_KEY);
    const parsed = raw ? JSON.parse(raw) : {};
    const vmode: ReaderViewMode =
      parsed.vmode === 'scroll' || parsed.vmode === 'spread' ? parsed.vmode : 'page';
    const fit: ReaderFitMode = ['contain', 'width', 'height', 'full'].includes(parsed.fit)
      ? parsed.fit
      : 'contain';
    const rot: ReaderRotation = [0, 90, 180, 270].includes(Number(parsed.rot))
      ? (Number(parsed.rot) as ReaderRotation)
      : 0;
    const readingWidth = normalizeReadingWidth(parsed.readingWidth ?? 100);
    const direction: ReaderDirection = parsed.direction === 'rtl' ? 'rtl' : 'ltr';
    const coverOffset = parsed.coverOffset !== undefined ? Boolean(parsed.coverOffset) : true;
    // The old seamlessScroll default was saved even without an explicit choice.
    const showScrollPageGaps = parsed.showScrollPageGaps === true;
    const autoHideHud = parsed.autoHideHud !== undefined ? Boolean(parsed.autoHideHud) : true;
    return { vmode, fit, rot, readingWidth, direction, coverOffset, showScrollPageGaps, autoHideHud };
  } catch {
    return {
      vmode: 'page',
      fit: 'contain',
      rot: 0,
      readingWidth: 100,
      direction: 'ltr',
      coverOffset: true,
      showScrollPageGaps: false,
      autoHideHud: true,
    };
  }
}

function saveGlobalReaderPrefs(prefs: GlobalReaderPrefs) {
  try {
    localStorage.setItem(GLOBAL_READER_SETTINGS_KEY, JSON.stringify(prefs));
  } catch {
    // ignore
  }
}

interface ChapterDescriptor {
  id: string; // photo_id (online) or chapter prefix '001' (local)
  sort: string;
  label: string;
}

interface ResolvedBookSession {
  kind: 'edition' | 'zip' | 'dir' | 'online';
  storageKey: string;
  mirrorKeys: string[];
  albumId?: string;
  dirName?: string;
  bookTitle: string;
  chapterTitle: string;
  currentChapterId: string;
  chapters: ChapterDescriptor[];
  pageUrls: string[];
  source?: string;
  folderId?: string;
}

const EDITION_COAST_PAGES = [
  '/static/art/coast-1.webp',
  '/static/art/coast-2.webp',
  '/static/art/coast-3.webp',
];

export interface ReaderViewProps {
  query: URLSearchParams;
  standalone?: boolean;
}

export const ReaderView: React.FC<ReaderViewProps> = ({ query, standalone = false }) => {
  const theme = useTheme();
  const toasts = useToasts();

  const [prefs, setPrefs] = useState<GlobalReaderPrefs>(() => loadGlobalReaderPrefs());
  const [showHairline, setShowHairline] = useState<boolean>(() => {
    try {
      return localStorage.getItem(HAIRLINE_KEY) !== '0';
    } catch {
      return true;
    }
  });

  const [session, setSession] = useState<ResolvedBookSession | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reloadSeq, setReloadSeq] = useState<number>(0);

  const [curPg, setCurPg] = useState<number>(0);
  const [zoom, setZoom] = useState<number>(1);
  const [hudVisible, setHudVisible] = useState<boolean>(true);
  const [cursorHidden, setCursorHidden] = useState<boolean>(false);
  const [settingsOpen, setSettingsOpen] = useState<boolean>(false);
  const [chaptersOpen, setChaptersOpen] = useState<boolean>(false);
  const [moreSheetOpen, setMoreSheetOpen] = useState<boolean>(false);
  const [randomBusy, setRandomBusy] = useState<boolean>(false);
  const [deleting, setDeleting] = useState(false);
  const deletedSessionRef = useRef<ResolvedBookSession | null>(null);
  const pendingCanvasClick = useRef<ReturnType<typeof setTimeout> | null>(null);
  const scrollKeyRef = useRef<string | null>(null);
  const pinnedPageRef = useRef<{ page: number; position: number } | null>(null);

  // Page natural dimensions & error states
  const [pageDims, setPageDims] = useState<Record<number, { w: number; h: number }>>({});
  const [failedPages, setFailedPages] = useState<Set<number>>(() => new Set());
  const [singleLoading, setSingleLoading] = useState<boolean>(false);

  const [viewportSize, setViewportSize] = useState<{ w: number; h: number }>(() => ({
    w: typeof window !== 'undefined' ? window.innerWidth : 1280,
    h: typeof window !== 'undefined' ? window.innerHeight : 800,
  }));

  const readerRootRef = useRef<HTMLDivElement | null>(null);
  const vpRef = useRef<HTMLDivElement | null>(null);
  const progressRef = useRef<HTMLInputElement | null>(null);
  const imgElsRef = useRef<Map<number, HTMLImageElement>>(new Map());
  const imagePoolRef = useRef<ReaderImagePool | null>(null);
  const scrollMotionRef = useRef<ScrollMotionController | null>(null);
  const chapterAbortRef = useRef<AbortController | null>(null);
  const randomAbortRef = useRef<AbortController | null>(null);
  const curPgRef = useRef<number>(0);
  curPgRef.current = curPg;
  const sessionRef = useRef<ResolvedBookSession | null>(null);
  const sessionBookKey = useRef('');
  const resolvedQuery = useRef('');
  sessionRef.current = session;

  // Pan dragging state for zoomed single/spread mode
  const dragStateRef = useRef<{
    active: boolean;
    moved: boolean;
    startX: number;
    startY: number;
    scrollLeft: number;
    scrollTop: number;
  }>({ active: false, moved: false, startX: 0, startY: 0, scrollLeft: 0, scrollTop: 0 });

  // Smart immersive HUD & idle cursor state refs (zero re-render overhead on pointer/scroll events)
  const hudHideTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const hudHoveredRef = useRef<boolean>(false);
  const hudInteractingRef = useRef<boolean>(false);
  const hudInHotZoneRef = useRef<boolean>(false);
  const hudVisibleRef = useRef<boolean>(hudVisible);
  hudVisibleRef.current = hudVisible;
  const hudLocked =
    !prefs.autoHideHud || settingsOpen || chaptersOpen || moreSheetOpen || randomBusy;
  const hudLockedRef = useRef<boolean>(hudLocked);
  hudLockedRef.current = hudLocked;

  const cursorHideTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const cursorHiddenRef = useRef<boolean>(cursorHidden);
  cursorHiddenRef.current = cursorHidden;
  const lastMousePosRef = useRef<{ x: number; y: number } | null>(null);
  const cursorLocked = settingsOpen || chaptersOpen || moreSheetOpen;
  const cursorLockedRef = useRef<boolean>(cursorLocked);
  cursorLockedRef.current = cursorLocked;

  const programmaticScrollUntilRef = useRef<number>(0);
  const lastScrollPosRef = useRef<number>(0);
  const scrollHideAccumRef = useRef<number>(0);

  const markProgrammaticScroll = useCallback((durationMs = 260) => {
    programmaticScrollUntilRef.current = performance.now() + durationMs;
    scrollHideAccumRef.current = 0;
  }, []);

  const cancelCursorHide = useCallback(() => {
    if (cursorHideTimerRef.current !== null) {
      clearTimeout(cursorHideTimerRef.current);
      cursorHideTimerRef.current = null;
    }
  }, []);

  const revealCursor = useCallback(() => {
    if (cursorHiddenRef.current) {
      cursorHiddenRef.current = false;
      // Remove class synchronously on the same frame for 0ms OS cursor wake
      readerRootRef.current?.classList.remove('cursor-hidden');
      setCursorHidden(false);
    }
  }, []);

  const scheduleCursorHide = useCallback(
    (delayMs = CURSOR_HIDE_DELAY_MS) => {
      cancelCursorHide();
      if (
        typeof window !== 'undefined' &&
        window.matchMedia &&
        !window.matchMedia('(pointer: fine)').matches
      ) {
        return;
      }
      if (cursorLockedRef.current || hudHoveredRef.current || hudInteractingRef.current) {
        return;
      }
      cursorHideTimerRef.current = setTimeout(() => {
        cursorHideTimerRef.current = null;
        if (cursorLockedRef.current || hudHoveredRef.current || hudInteractingRef.current) {
          return;
        }
        cursorHiddenRef.current = true;
        readerRootRef.current?.classList.add('cursor-hidden');
        setCursorHidden(true);
      }, delayMs);
    },
    [cancelCursorHide]
  );

  const revealCursorAndScheduleHide = useCallback(() => {
    revealCursor();
    scheduleCursorHide();
  }, [revealCursor, scheduleCursorHide]);

  const cancelAutoHide = useCallback(() => {
    if (hudHideTimerRef.current !== null) {
      clearTimeout(hudHideTimerRef.current);
      hudHideTimerRef.current = null;
    }
  }, []);

  const scheduleAutoHide = useCallback(
    (delayMs = HUD_OPEN_HIDE_DELAY_MS) => {
      cancelAutoHide();
      if (hudLockedRef.current || hudHoveredRef.current || hudInteractingRef.current) {
        return;
      }
      hudHideTimerRef.current = setTimeout(() => {
        hudHideTimerRef.current = null;
        if (hudLockedRef.current || hudHoveredRef.current || hudInteractingRef.current) {
          return;
        }
        setHudVisible(false);
      }, delayMs);
    },
    [cancelAutoHide]
  );

  const toggleHudVisible = useCallback(() => {
    if (hudVisibleRef.current) {
      cancelAutoHide();
      setHudVisible(false);
    } else {
      setHudVisible(true);
      scheduleAutoHide(HUD_OPEN_HIDE_DELAY_MS);
    }
  }, [cancelAutoHide, scheduleAutoHide]);

  const handleHudMouseEnter = useCallback(() => {
    hudHoveredRef.current = true;
    cancelAutoHide();
    cancelCursorHide();
    revealCursor();
  }, [cancelAutoHide, cancelCursorHide, revealCursor]);

  const handleHudMouseLeave = useCallback(() => {
    hudHoveredRef.current = false;
    if (
      hudVisibleRef.current &&
      !hudInHotZoneRef.current &&
      !hudInteractingRef.current &&
      !hudLockedRef.current
    ) {
      scheduleAutoHide(HUD_LEAVE_HIDE_DELAY_MS);
    }
    scheduleCursorHide();
  }, [scheduleAutoHide, scheduleCursorHide]);

  const handleHudPointerDown = useCallback(() => {
    hudInteractingRef.current = true;
    cancelAutoHide();
    cancelCursorHide();
    revealCursor();
  }, [cancelAutoHide, cancelCursorHide, revealCursor]);

  const handleReaderMouseMove = useCallback(
    (e: React.MouseEvent<HTMLDivElement>) => {
      if (
        typeof window !== 'undefined' &&
        window.matchMedia &&
        !window.matchMedia('(pointer: fine)').matches
      ) {
        return;
      }

      // Ignore synthetic mousemove events with identical coordinates (e.g. triggered by scroll/layout)
      const prevPos = lastMousePosRef.current;
      if (!prevPos || prevPos.x !== e.clientX || prevPos.y !== e.clientY) {
        lastMousePosRef.current = { x: e.clientX, y: e.clientY };
        revealCursorAndScheduleHide();
      }

      const inHotZone =
        e.clientY <= HUD_TOP_HOTZONE_PX ||
        e.clientY >= window.innerHeight - HUD_BOTTOM_HOTZONE_PX;
      const wasInHotZone = hudInHotZoneRef.current;
      if (inHotZone === wasInHotZone) return;
      hudInHotZoneRef.current = inHotZone;

      if (inHotZone) {
        cancelAutoHide();
        if (!hudVisibleRef.current) {
          setHudVisible(true);
        }
      } else if (
        hudVisibleRef.current &&
        !hudHoveredRef.current &&
        !hudInteractingRef.current &&
        !hudLockedRef.current
      ) {
        scheduleAutoHide(HUD_LEAVE_HIDE_DELAY_MS);
      }
    },
    [cancelAutoHide, scheduleAutoHide, revealCursorAndScheduleHide]
  );

  const handleReaderMouseLeave = useCallback(() => {
    hudInHotZoneRef.current = false;
    hudHoveredRef.current = false;
    lastMousePosRef.current = null;
    cancelCursorHide();
    revealCursor();
    if (hudVisibleRef.current && !hudInteractingRef.current && !hudLockedRef.current) {
      scheduleAutoHide(HUD_LEAVE_HIDE_DELAY_MS);
    }
  }, [scheduleAutoHide, cancelCursorHide, revealCursor]);

  const handleViewportScroll = useCallback(() => {
    if (prefs.vmode !== 'scroll') return;
    const vp = vpRef.current;
    if (!vp) return;
    const sideways = prefs.rot === 90 || prefs.rot === 270;
    const pos = sideways ? vp.scrollLeft : vp.scrollTop;

    if (performance.now() < programmaticScrollUntilRef.current) {
      lastScrollPosRef.current = pos;
      scrollHideAccumRef.current = 0;
      return;
    }

    const rawDelta = pos - lastScrollPosRef.current;
    lastScrollPosRef.current = pos;
    const forwardDelta = prefs.rot === 180 || prefs.rot === 90 ? -rawDelta : rawDelta;

    if (
      !hudVisibleRef.current ||
      hudLockedRef.current ||
      hudHoveredRef.current ||
      hudInteractingRef.current ||
      hudInHotZoneRef.current
    ) {
      scrollHideAccumRef.current = 0;
      return;
    }

    if (forwardDelta > 0) {
      scrollHideAccumRef.current += forwardDelta;
      if (scrollHideAccumRef.current >= HUD_SCROLL_HIDE_DELTA_PX) {
        cancelAutoHide();
        setHudVisible(false);
        scrollHideAccumRef.current = 0;
      }
    } else if (forwardDelta < -12) {
      scrollHideAccumRef.current = 0;
    }
  }, [prefs.vmode, prefs.rot, cancelAutoHide]);

  // Release HUD drag-interaction lock on global pointerup / pointercancel
  useEffect(() => {
    const onPointerEnd = () => {
      if (!hudInteractingRef.current) return;
      hudInteractingRef.current = false;
      if (
        hudVisibleRef.current &&
        !hudHoveredRef.current &&
        !hudInHotZoneRef.current &&
        !hudLockedRef.current
      ) {
        scheduleAutoHide(HUD_LEAVE_HIDE_DELAY_MS);
      }
      scheduleCursorHide();
    };
    window.addEventListener('pointerup', onPointerEnd);
    window.addEventListener('pointercancel', onPointerEnd);
    return () => {
      window.removeEventListener('pointerup', onPointerEnd);
      window.removeEventListener('pointercancel', onPointerEnd);
    };
  }, [scheduleAutoHide, scheduleCursorHide]);

  // Coordinate cursor auto-hide when overlays open/close or a new book opens
  useEffect(() => {
    if (cursorLocked) {
      cancelCursorHide();
      revealCursor();
      return;
    }
    if (!loading && session) {
      scheduleCursorHide();
    }
  }, [cursorLocked, loading, session, cancelCursorHide, revealCursor, scheduleCursorHide]);

  // Coordinate auto-hide timer when lock state, autoHideHud preference, or book session changes
  useEffect(() => {
    if (!prefs.autoHideHud) {
      cancelAutoHide();
      setHudVisible(true);
      return;
    }
    if (hudLocked) {
      cancelAutoHide();
      if (settingsOpen || chaptersOpen || moreSheetOpen) {
        setHudVisible(true);
      }
      return;
    }
    if (!loading && session && hudVisibleRef.current) {
      scheduleAutoHide(HUD_OPEN_HIDE_DELAY_MS);
    }
  }, [
    prefs.autoHideHud,
    hudLocked,
    settingsOpen,
    chaptersOpen,
    moreSheetOpen,
    loading,
    session,
    cancelAutoHide,
    scheduleAutoHide,
  ]);

  // Activate reader canvas theme & body class on mount, clean up strictly on unmount
  useEffect(() => {
    setReaderThemeActive(true);
    document.body.classList.add('reader-active');

    const cleanup = () => {
      cancelAutoHide();
      cancelCursorHide();
      chapterAbortRef.current?.abort();
      randomAbortRef.current?.abort();
      scrollMotionRef.current?.stop();
      if (pendingCanvasClick.current !== null) clearTimeout(pendingCanvasClick.current);
      imagePoolRef.current?.destroy();
      if (window.__readerScrollObs) {
        window.__readerScrollObs.disconnect();
        window.__readerScrollObs = null;
      }
      document.body.classList.remove('reader-active');
      if (!standalone) {
        setReaderThemeActive(false);
      }
    };
    window.__readerCleanup = cleanup;

    return () => {
      cleanup();
      window.__readerCleanup = null;
    };
  }, [standalone, cancelAutoHide, cancelCursorHide]);

  // Track viewport resize
  useEffect(() => {
    const onResize = () => {
      setViewportSize({ w: window.innerWidth, h: window.innerHeight });
    };
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);

  const updatePrefs = useCallback((patch: Partial<GlobalReaderPrefs>) => {
    setPrefs((prev) => {
      const next = { ...prev, ...patch };
      saveGlobalReaderPrefs(next);
      return next;
    });
  }, []);

  // Reset lingering zoom/scroll offset cleanly when switching reading modes
  useLayoutEffect(() => {
    if (prefs.vmode === 'scroll') {
      setZoom(1);
    } else if (vpRef.current) {
      vpRef.current.scrollTop = 0;
      vpRef.current.scrollLeft = 0;
    }
  }, [prefs.vmode]);

  // Preserve the exact comic panel focal point when resizing scroll width
  const pendingScrollAnchorRef = useRef<{ pageIdx: number; ratio: number } | null>(null);

  const setReadingWidthSmooth = useCallback(
    (rawWidth: number) => {
      const nextWidth = normalizeReadingWidth(rawWidth);
      const vp = vpRef.current;
      if (vp && prefs.vmode === 'scroll') {
        const sideways = prefs.rot === 90 || prefs.rot === 270;
        const pageIdx = curPgRef.current;
        const pageEl = vp.querySelector<HTMLElement>(`.spage[data-pg="${pageIdx}"]`);
        if (pageEl) {
          const offset = sideways
            ? vp.scrollLeft - pageEl.offsetLeft
            : vp.scrollTop - pageEl.offsetTop;
          const span = Math.max(1, sideways ? pageEl.offsetWidth : pageEl.offsetHeight);
          pendingScrollAnchorRef.current = { pageIdx, ratio: offset / span };
        }
      }
      updatePrefs({ readingWidth: nextWidth });
    },
    [prefs.vmode, prefs.rot, updatePrefs]
  );

  useLayoutEffect(() => {
    const anchor = pendingScrollAnchorRef.current;
    if (!anchor || prefs.vmode !== 'scroll') return;
    pendingScrollAnchorRef.current = null;
    const vp = vpRef.current;
    const pageEl = vp?.querySelector<HTMLElement>(`.spage[data-pg="${anchor.pageIdx}"]`);
    if (!vp || !pageEl) return;
    markProgrammaticScroll();
    const sideways = prefs.rot === 90 || prefs.rot === 270;
    if (sideways) {
      vp.scrollLeft = Math.max(0, pageEl.offsetLeft + anchor.ratio * pageEl.offsetWidth);
    } else {
      vp.scrollTop = Math.max(0, pageEl.offsetTop + anchor.ratio * pageEl.offsetHeight);
    }
  }, [prefs.readingWidth, prefs.vmode, prefs.rot, markProgrammaticScroll]);

  // Resolve query parameters
  const editionParam = query.get('edition') || '';
  const dirParam = query.get('dir') || '';
  const aidParam = query.get('aid') || '';
  const chapterParam = query.get('chapter') || '';
  const chaptersListParam = query.get('chapters') || '';
  const titleParam = query.get('title') || '';
  const volumeParam = query.get('volume') || '';
  const sourceParam = query.get('source') || '';
  const folderIdParam = query.get('folder_id') || '';

  const queryIdentity = query.toString();
  const hybrid = query.get('hybrid') === '1';

  // Load book / chapter metadata
  useEffect(() => {
    chapterAbortRef.current?.abort();
    randomAbortRef.current?.abort();
    randomAbortRef.current = null;
    setRandomBusy(false);

    const controller = new AbortController();
    chapterAbortRef.current = controller;

    setLoading(true);
    const bookKey = JSON.stringify([editionParam, dirParam, aidParam, titleParam]);
    if (sessionBookKey.current !== bookKey) setSession(null);
    sessionBookKey.current = bookKey;
    deletedSessionRef.current = null;
    setLoadError(null);
    setPageDims({});
    setFailedPages(new Set());
    setZoom(1);

    async function loadSession() {
      try {
        // Case 1: Built-in Edition ("coast")
        if (editionParam === 'coast') {
          const storageKey = 'edition:coast';
          const bm = readBookmark(storageKey);
          const initialPg = bm
            ? Math.min(EDITION_COAST_PAGES.length - 1, Math.max(0, bm.curPg))
            : 0;

          if (controller.signal.aborted) return;
          resolvedQuery.current = queryIdentity;
          setSession({
            kind: 'edition',
            storageKey,
            mirrorKeys: [],
            bookTitle: '海岸来信',
            chapterTitle: '海岸来信 · 短篇画册',
            currentChapterId: '001',
            chapters: [{ id: '001', sort: '1', label: '全一册 · 海岸来信' }],
            pageUrls: EDITION_COAST_PAGES,
          });
          setCurPg(initialPg);
          setLoading(false);
          return;
        }

        let resolvedDir = dirParam;
        let resolvedChapter = chapterParam;
        const hybridChapters = new Set<string>();
        if (hybrid && aidParam) {
          const local = await api.checkLocal(aidParam, { signal: controller.signal });
          if (controller.signal.aborted) return;
          const zip = local.mode === 'zip' ? local.chapters || [] : [];
          const directory = local.directory_chapters ?? (local.mode === 'dir' ? local.chapters || [] : []);
          for (const chapter of [...directory, ...zip]) hybridChapters.add(chapter);
          const sorted = [...hybridChapters].sort((a, b) => Number(a) - Number(b));
          resolvedChapter = hybridChapters.has(chapterParam) ? chapterParam : sorted[0] || chapterParam;
          const prefersZip = local.zip_preferred_chapters?.includes(resolvedChapter) ??
            (zip.includes(resolvedChapter) && (local.prefer_zip || !directory.includes(resolvedChapter)));
          if (prefersZip) {
            resolvedDir = `zip:${aidParam}`;
          } else if (directory.includes(resolvedChapter) && local.album_dir) {
            resolvedDir = local.album_dir;
          }
        }

        // Case 2: Local ZIP (`dir=zip:<aid>`)
        if (resolvedDir.startsWith('zip:')) {
          const zipAid = resolvedDir.slice(4).trim();
          const zipData = await api.listZipImages(zipAid, { signal: controller.signal });
          if (controller.signal.aborted) return;

          const chapKeys = Object.keys(zipData.chapters || {}).sort((a, b) => Number(a) - Number(b));
          if (chapKeys.length === 0) {
            throw new Error('压缩包内未找到有效章节图片');
          }

          const storageKey = `local_zip:${zipAid}`;
          const unified = getUnifiedBookmark({ albumId: zipAid });
          const targetChap =
            resolvedChapter && zipData.chapters[resolvedChapter]
              ? resolvedChapter
              : unified?.chapter && zipData.chapters[unified.chapter]
                ? unified.chapter
                : chapKeys[0];

          const files = zipData.chapters[targetChap]?.files || [];
          const pageUrls = files.map(
            (f) =>
              `/api/local/zip-image?album_id=${encodeURIComponent(zipAid)}&file=${encodeURIComponent(f)}`
          );

          const initialPg =
            unified && (unified.chapter === targetChap || (!unified.chapter && (hybridChapters.size || chapKeys.length) === 1))
              ? Math.min(Math.max(0, pageUrls.length - 1), Math.max(0, unified.curPg))
              : 0;

          const chapterList = hybridChapters.size
            ? [...hybridChapters].sort((a, b) => Number(a) - Number(b)) : chapKeys;
          const chapters: ChapterDescriptor[] = chapterList.map((ck, idx) => ({
            id: ck,
            sort: String(Number(ck) || idx + 1),
            label: `第 ${Number(ck) || idx + 1} 章`,
          }));

          resolvedQuery.current = queryIdentity;
          setSession({
            kind: 'zip',
            storageKey,
            mirrorKeys: [zipAid],
            albumId: zipAid,
            dirName: resolvedDir,
            bookTitle: zipData.album_title || `JM${zipAid}`,
            chapterTitle:
              chapters.length > 1
                ? `${zipData.album_title || `JM${zipAid}`} · 第 ${Number(targetChap) || 1} 章`
                : zipData.album_title || `JM${zipAid}`,
            currentChapterId: targetChap,
            chapters,
            pageUrls,
          });
          setCurPg(initialPg);
          setLoading(false);
          void api.markAlbumRead(zipAid).catch(() => {});
          return;
        }

        // Case 3: Local Directory (`dir=<folderName>`)
        if (resolvedDir) {
          const explicitChapters = chaptersListParam
            ? chaptersListParam
                .split(',')
                .map((s) => s.trim())
                .filter(Boolean)
            : [];
          const storageKey = `local_${resolvedDir}`;
          const bm = getUnifiedBookmark({ albumId: aidParam || null, dirName: resolvedDir });
          const preferred = resolvedChapter || bm?.chapter || '';
          const candidates = [...new Set([preferred, ...explicitChapters, '001'].filter(Boolean))];
          let targetChap = candidates[0] || '001';
          let files: string[] = [];
          for (const chapter of candidates) {
            const result = await api.listDirImages(resolvedDir, chapter, { signal: controller.signal });
            if (controller.signal.aborted) return;
            if (result.images?.length) {
              targetChap = chapter;
              files = result.images;
              break;
            }
          }
          if (!files.length) throw new Error('本地目录中未找到章节图片');

          const pageUrls = files.map(
            (f) =>
              `/api/local/dir-image?name=${encodeURIComponent(resolvedDir)}&file=${encodeURIComponent(f)}`
          );
          const allChapIds = hybridChapters.size
            ? [...hybridChapters].sort((a, b) => Number(a) - Number(b))
            : [...new Set([...explicitChapters, targetChap])]
                .filter((chapter) => !candidates.slice(0, candidates.indexOf(targetChap)).includes(chapter));
          const chapters: ChapterDescriptor[] = allChapIds.map((ck, idx) => ({
            id: ck,
            sort: String(Number(ck) || idx + 1),
            label: `第 ${Number(ck) || idx + 1} 章`,
          }));

          const initialPg =
            bm && (bm.chapter === targetChap || (!bm.chapter && allChapIds.length === 1))
              ? Math.min(Math.max(0, pageUrls.length - 1), Math.max(0, bm.curPg))
              : 0;

          resolvedQuery.current = queryIdentity;
          setSession({
            kind: 'dir',
            storageKey,
            mirrorKeys: aidParam ? [`local_zip:${aidParam}`, aidParam] : [],
            albumId: aidParam || undefined,
            dirName: resolvedDir,
            bookTitle: resolvedDir,
            chapterTitle:
              chapters.length > 1
                ? `${resolvedDir} · 第 ${Number(targetChap) || 1} 章`
                : resolvedDir,
            currentChapterId: targetChap,
            chapters,
            pageUrls,
          });
          setCurPg(initialPg);
          setLoading(false);
          if (aidParam) {
            void api.markAlbumRead(aidParam).catch(() => {});
          }
          return;
        }

        // Case 4: Online / Hybrid (`title=<aid>&volume=<pid>`)
        if (titleParam) {
          const album = await api.getAlbum(titleParam, { signal: controller.signal });
          if (controller.signal.aborted) return;

          const episodes: EpisodeItem[] = album.episode_list || [];
          if (episodes.length === 0) {
            throw new Error('该作品暂无可用章节');
          }

          const bm = getUnifiedBookmark({ albumId: titleParam });
          const savedEpisode = episodes.find((episode, idx) =>
            (bm?.photoId && String(episode.photo_id) === bm.photoId) ||
            (bm?.chapter && String(Number(episode.sort) || idx + 1).padStart(3, '0') === bm.chapter));
          const targetVolume = volumeParam && episodes.some((ep) => String(ep.photo_id) === volumeParam)
            ? volumeParam : String(savedEpisode?.photo_id ?? episodes[0].photo_id);

          const cfg = await api.getChapterConfig(titleParam, targetVolume, {
            signal: controller.signal,
          });
          if (controller.signal.aborted) return;

          const numPages = Number(cfg.numPages || 0);
          if (numPages <= 0) {
            throw new Error('章节没有可用页面');
          }

          const pageUrls = Array.from(
            { length: numPages },
            (_, idx) =>
              `/api/local/image/${encodeURIComponent(titleParam)}/${encodeURIComponent(targetVolume)}/${idx}`
          );

          const chapters: ChapterDescriptor[] = episodes.map((ep, idx) => ({
            id: String(ep.photo_id),
            sort: String(ep.sort || idx + 1),
            label: formatChapterLabel(idx, ep),
          }));

          const activeEpIdx = chapters.findIndex((c) => c.id === targetVolume);
          const activeLabel = activeEpIdx >= 0 ? chapters[activeEpIdx].label : '';
          const bookName = album.name || `JM${titleParam}`;
          const initialPg =
            bm && (String(savedEpisode?.photo_id) === targetVolume || (!bm.photoId && !bm.chapter && chapters.length === 1))
              ? Math.min(numPages - 1, Math.max(0, bm.curPg))
              : 0;

          resolvedQuery.current = queryIdentity;
          setSession({
            kind: 'online',
            storageKey: titleParam,
            mirrorKeys: [`local_zip:${titleParam}`],
            albumId: titleParam,
            bookTitle: bookName,
            chapterTitle:
              chapters.length > 1 ? `${bookName} · ${activeLabel}` : bookName,
            currentChapterId: targetVolume,
            chapters,
            pageUrls,
            source: sourceParam || undefined,
            folderId: folderIdParam || undefined,
          });
          setCurPg(initialPg);
          setLoading(false);
          void api.markAlbumRead(titleParam).catch(() => {});
          return;
        }

        throw new Error('未指定要阅读的作品或目录');
      } catch (err) {
        if (controller.signal.aborted || (err instanceof ApiError && err.code === 'ABORTED')) {
          return;
        }
        setLoadError(err instanceof Error ? err.message : '加载章节失败');
        setLoading(false);
      }
    }

    void loadSession();

    return () => {
      controller.abort();
    };
  }, [queryIdentity, reloadSeq]);

  const totalPages = session?.pageUrls.length || 0;
  const safeCurPg = totalPages > 0 ? Math.min(totalPages - 1, Math.max(0, curPg)) : 0;

  // Persist reading bookmark & recent list synchronously whenever session or curPg changes
  useEffect(() => {
    if (!session || resolvedQuery.current !== queryIdentity || deletedSessionRef.current === session ||
        loading || loadError || totalPages <= 0) return;

    const clampedPg = Math.min(totalPages - 1, Math.max(0, curPg));
    writeBookmark(
      session.storageKey,
      {
        photoId: session.kind === 'online' ? session.currentChapterId : undefined,
        chapter:
          session.kind === 'online'
            ? session.chapters.find((chapter) => chapter.id === session.currentChapterId)?.sort.padStart(3, '0')
            : session.currentChapterId,
        curPg: clampedPg,
        totalPg: totalPages,
        updatedAt: Date.now(),
      },
      session.mirrorKeys
    );

    const currentHref = standalone
      ? window.location.pathname + window.location.search
      : window.location.hash || '#reader';

    recordRecentReading({
      key: session.storageKey,
      id: session.albumId || (session.kind === 'edition' ? 'edition:coast' : undefined),
      title: session.bookTitle,
      subtitle: session.chapters.length > 1 ? session.chapterTitle : undefined,
      href: currentHref.startsWith('/reader?') ? '#' + currentHref.slice(1) : currentHref,
      cover:
        session.kind === 'edition'
          ? EDITION_COAST_PAGES[0]
          : session.albumId
            ? `/api/local/cover/${encodeURIComponent(session.albumId)}`
            : session.dirName
              ? `/api/local/dir-cover?name=${encodeURIComponent(session.dirName)}`
              : undefined,
      dir: session.dirName,
      aid: session.albumId,
      chapter:
        session.kind === 'zip' || session.kind === 'dir'
          ? session.currentChapterId
          : undefined,
      volume: session.kind === 'online' ? session.currentChapterId : undefined,
      curPg: clampedPg,
      totalPg: totalPages,
    });
  }, [session, loading, loadError, queryIdentity, curPg, totalPages, standalone]);

  // Update document.title
  useEffect(() => {
    if (session?.chapterTitle) {
      document.title = `${session.chapterTitle} · JM Reader`;
    }
  }, [session?.chapterTitle]);

  // Wide landscape pages set for Double-Page Spread
  const widePages = useMemo(() => {
    const set = new Set<number>();
    for (const [k, dim] of Object.entries(pageDims)) {
      if (dim.w > dim.h * 1.15) {
        set.add(Number(k));
      }
    }
    return set;
  }, [pageDims]);

  const spreadGroups = useMemo(
    () =>
      prefs.vmode === 'spread'
        ? computeSpreadGroups(totalPages, prefs.coverOffset, widePages)
        : [],
    [prefs.vmode, totalPages, prefs.coverOffset, widePages]
  );

  const activeSpreadIdx = useMemo(
    () => (prefs.vmode === 'spread' ? findSpreadIndexForPage(spreadGroups, safeCurPg) : 0),
    [prefs.vmode, spreadGroups, safeCurPg]
  );

  const activeSpread = spreadGroups[activeSpreadIdx] || null;

  // Chapter navigation helper (cancels any superseded switch via URL update -> useEffect)
  const switchChapter = useCallback(
    (targetChapterId: string) => {
      if (!session) return;
      setChaptersOpen(false);
      randomAbortRef.current?.abort();
      randomAbortRef.current = null;
      setRandomBusy(false);

      const requestedId =
        session.kind === 'online' ? volumeParam || session.currentChapterId : chapterParam || session.currentChapterId;
      if (targetChapterId === requestedId && !loading) return;

      const nextQs = new URLSearchParams(query);
      if (session.kind === 'online') {
        nextQs.set('volume', targetChapterId);
      } else {
        nextQs.set('chapter', targetChapterId);
      }

      if (standalone) {
        const nextUrl = `/reader?${nextQs.toString()}`;
        window.history.replaceState(window.history.state, '', nextUrl);
        window.dispatchEvent(new PopStateEvent('popstate'));
      } else {
        navigate(`#reader?${nextQs.toString()}`, { replace: true });
      }
    },
    [session, query, standalone, volumeParam, chapterParam, loading]
  );

  const activeChapterIdx = useMemo(() => {
    if (!session) return -1;
    return session.chapters.findIndex((c) => c.id === session.currentChapterId);
  }, [session]);

  const hasPrevChapter = activeChapterIdx > 0;
  const hasNextChapter = Boolean(
    session && activeChapterIdx >= 0 && activeChapterIdx < session.chapters.length - 1
  );

  // Jump to exact 0-based page
  const jumpToPage = useCallback(
    (targetZeroBased: number) => {
      if (!session || totalPages <= 0) return;
      const clamped = Math.min(totalPages - 1, Math.max(0, Math.floor(targetZeroBased)));
      curPgRef.current = clamped;
      setCurPg(clamped);
      setZoom(1);

      if (prefs.vmode === 'scroll') {
        const vp = vpRef.current;
        const pageEl = vp?.querySelector<HTMLElement>(`.spage[data-pg="${clamped}"]`);
        if (vp && pageEl) {
          scrollMotionRef.current?.stop();
          markProgrammaticScroll();
          const sideways = prefs.rot === 90 || prefs.rot === 270;
          if (sideways) {
            vp.scrollLeft = pageEl.offsetLeft - Math.max(0, (vp.clientWidth - pageEl.offsetWidth) / 2);
          } else {
            vp.scrollTop = pageEl.offsetTop - Math.max(0, (vp.clientHeight - pageEl.offsetHeight) / 2);
          }
          pinnedPageRef.current = { page: clamped, position: sideways ? vp.scrollLeft : vp.scrollTop };
          imagePoolRef.current?.syncActiveWindow(new Set([clamped]), clamped, totalPages);
        }
      } else if (vpRef.current) {
        vpRef.current.scrollTop = 0;
        vpRef.current.scrollLeft = 0;
      }
    },
    [session, totalPages, prefs.vmode, prefs.rot, markProgrammaticScroll]
  );

  // Native `change` event listener on #reader-progress so programmatic dispatchEvent(new Event('change')) works!
  useEffect(() => {
    const el = progressRef.current;
    if (!el) return;
    const handleNativeChange = () => {
      const val = Number(el.value);
      if (Number.isFinite(val)) {
        jumpToPage(val - 1);
      }
    };
    el.addEventListener('change', handleNativeChange);
    return () => el.removeEventListener('change', handleNativeChange);
  }, [jumpToPage, loading]);

  const stepForward = useCallback(() => {
    if (!session || totalPages <= 0) return;
    if (prefs.vmode === 'spread' && spreadGroups.length > 0) {
      if (activeSpreadIdx + 1 < spreadGroups.length) {
        jumpToPage(spreadGroups[activeSpreadIdx + 1].startPage);
      } else if (hasNextChapter) {
        switchChapter(session.chapters[activeChapterIdx + 1].id);
      } else {
        showToast('已抵达最后一页', 'info', 1800);
      }
      return;
    }

    if (curPgRef.current + 1 < totalPages) {
      jumpToPage(curPgRef.current + 1);
    } else if (hasNextChapter) {
      switchChapter(session.chapters[activeChapterIdx + 1].id);
    } else {
      showToast('已抵达最后一页', 'info', 1800);
    }
  }, [
    session,
    totalPages,
    prefs.vmode,
    spreadGroups,
    activeSpreadIdx,
    hasNextChapter,
    activeChapterIdx,
    jumpToPage,
    switchChapter,
  ]);

  const stepBackward = useCallback(() => {
    if (!session || totalPages <= 0) return;
    if (prefs.vmode === 'spread' && spreadGroups.length > 0) {
      if (activeSpreadIdx > 0) {
        jumpToPage(spreadGroups[activeSpreadIdx - 1].startPage);
      } else if (hasPrevChapter) {
        switchChapter(session.chapters[activeChapterIdx - 1].id);
      }
      return;
    }

    if (curPgRef.current > 0) {
      jumpToPage(curPgRef.current - 1);
    } else if (hasPrevChapter) {
      switchChapter(session.chapters[activeChapterIdx - 1].id);
    }
  }, [
    session,
    totalPages,
    prefs.vmode,
    spreadGroups,
    activeSpreadIdx,
    hasPrevChapter,
    activeChapterIdx,
    jumpToPage,
    switchChapter,
  ]);

  // Preload neighbor pages in single / spread mode
  useEffect(() => {
    if (!session || prefs.vmode === 'scroll' || totalPages <= 0) return;
    const targets = [curPg + 1, curPg + 2, curPg - 1, curPg + 3].filter(
      (i) => i >= 0 && i < totalPages
    );
    const preloaders: HTMLImageElement[] = [];
    for (const idx of targets) {
      const img = new Image();
      img.decoding = 'async';
      img.src = session.pageUrls[idx];
      preloaders.push(img);
    }
    return () => {
      for (const img of preloaders) {
        img.removeAttribute('src');
      }
    };
  }, [session, curPg, prefs.vmode, totalPages]);

  // Continuous Scroll Mode: ImagePool + IntersectionObserver + ScrollMotion setup
  useEffect(() => {
    if (!session || prefs.vmode !== 'scroll' || loading || loadError || totalPages <= 0) {
      if (window.__readerScrollObs) {
        window.__readerScrollObs.disconnect();
        window.__readerScrollObs = null;
      }
      imagePoolRef.current?.destroy();
      imagePoolRef.current = null;
      scrollMotionRef.current?.stop();
      scrollMotionRef.current = null;
      return;
    }

    const vp = vpRef.current;
    if (!vp) return;

    const pool = new ReaderImagePool({
      maxLoadConcurrency: 3,
      maxDecodeConcurrency: 2,
      maxRetainedNeighbors: 8,
      maxPixelBudget: 24_000_000,
    });
    imagePoolRef.current = pool;

    for (let i = 0; i < totalPages; i++) {
      const img = imgElsRef.current.get(i);
      if (img) {
        pool.registerPage(i, session.pageUrls[i], img, {
          onReady: (w, h) => {
            setPageDims((prev) => {
              if (prev[i]?.w === w && prev[i]?.h === h) return prev;
              return { ...prev, [i]: { w, h } };
            });
            setFailedPages((prev) => {
              if (!prev.has(i)) return prev;
              const next = new Set(prev);
              next.delete(i);
              return next;
            });
          },
          onError: () => {
            setFailedPages((prev) => {
              const next = new Set(prev);
              next.add(i);
              return next;
            });
          },
        });
      }
    }

    const nearby = new Set<number>();
    const visible = new Set<number>();
    const sideways = prefs.rot === 90 || prefs.rot === 270;
    const reverse = prefs.rot === 90 || prefs.rot === 180;
    const initialAnchor = Math.min(totalPages - 1, Math.max(0, curPgRef.current));
    const nodes = Array.from(vp.querySelectorAll<HTMLElement>('.spage'));
    const getPosition = () => sideways ? vp.scrollLeft : vp.scrollTop;
    const viewportSize = () => sideways ? vp.clientWidth : vp.clientHeight;
    const maxPosition = () => Math.max(0, (sideways ? vp.scrollWidth : vp.scrollHeight) - viewportSize());
    let trackingFrame: number | null = null;
    let preloadChanged = false;

    markProgrammaticScroll();
    if (sideways) {
      vp.scrollTop = 0;
      vp.scrollLeft = initialAnchor === 0 ? (reverse ? maxPosition() : 0) : nodes[initialAnchor]?.offsetLeft ?? 0;
    } else {
      vp.scrollLeft = 0;
      vp.scrollTop = initialAnchor === 0 ? (reverse ? maxPosition() : 0) : nodes[initialAnchor]?.offsetTop ?? 0;
    }
    pinnedPageRef.current = { page: initialAnchor, position: getPosition() };
    lastScrollPosRef.current = getPosition();
    pool.syncActiveWindow(new Set([initialAnchor]), initialAnchor, totalPages);

    function trackVisiblePage() {
      trackingFrame = null;
      const position = getPosition();
      const max = maxPosition();
      const pinned = pinnedPageRef.current;
      let anchor = curPgRef.current;
      if (pinned && Math.abs(position - pinned.position) <= 1) {
        anchor = pinned.page;
      } else {
        pinnedPageRef.current = null;
        if (max > 2 && (reverse ? position <= 2 : position >= max - 2)) {
          anchor = totalPages - 1;
        } else if (max > 2 && (reverse ? position >= max - 2 : position <= 2)) {
          anchor = 0;
        } else {
          const viewport = vp!.getBoundingClientRect();
          const start = sideways ? viewport.left : viewport.top;
          const end = sideways ? viewport.right : viewport.bottom;
          const center = (start + end) / 2;
          let bestDistance = Infinity;
          let bestOverlap = 0;
          for (const index of visible) {
            const bounds = nodes[index].getBoundingClientRect();
            const first = sideways ? bounds.left : bounds.top;
            const last = sideways ? bounds.right : bounds.bottom;
            const overlap = Math.min(end, last) - Math.max(start, first);
            if (overlap <= 0) continue;
            const distance = Math.max(first - center, center - last, 0);
            if (distance < bestDistance || (distance === bestDistance && overlap > bestOverlap)) {
              bestDistance = distance;
              bestOverlap = overlap;
              anchor = index;
            }
          }
        }
      }
      const anchorChanged = anchor !== curPgRef.current;
      if (anchorChanged) {
        curPgRef.current = anchor;
        setCurPg(anchor);
      }
      if (anchorChanged || preloadChanged) {
        preloadChanged = false;
        pool.syncActiveWindow(nearby, anchor, totalPages);
      }
    }

    function requestTracking() {
      if (trackingFrame === null) trackingFrame = requestAnimationFrame(trackVisiblePage);
    }

    function trackIntersections(entries: IntersectionObserverEntry[], targets: Set<number>) {
      for (const entry of entries) {
        const index = Number((entry.target as HTMLElement).dataset.pg);
        if (!Number.isInteger(index)) continue;
        if (entry.isIntersecting) targets.add(index);
        else targets.delete(index);
      }
      requestTracking();
    }

    const preloadObserver = new IntersectionObserver((entries) => {
      preloadChanged = true;
      trackIntersections(entries, nearby);
    }, { root: vp, rootMargin: '240px' });
    const pageObserver = new IntersectionObserver((entries) => trackIntersections(entries, visible),
      { root: vp });
    window.__readerScrollObs = preloadObserver;
    for (const node of nodes) {
      preloadObserver.observe(node);
      pageObserver.observe(node);
    }
    vp.addEventListener('scroll', requestTracking, { passive: true });

    const motion = createScrollMotion({
      now: () => performance.now(),
      requestFrame: (cb) => requestAnimationFrame(cb),
      cancelFrame: (id) => cancelAnimationFrame(id),
      getPosition,
      setPosition: (pos) => {
        if (sideways) vp.scrollLeft = pos;
        else vp.scrollTop = pos;
      },
      getViewportSize: viewportSize,
      getMaxPosition: maxPosition,
      prefersReducedMotion: () =>
        window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false,
    });
    scrollMotionRef.current = motion;

    return () => {
      if (trackingFrame !== null) cancelAnimationFrame(trackingFrame);
      vp.removeEventListener('scroll', requestTracking);
      pinnedPageRef.current = null;
      motion.stop();
      scrollMotionRef.current = null;
      preloadObserver.disconnect();
      pageObserver.disconnect();
      if (window.__readerScrollObs === preloadObserver) {
        window.__readerScrollObs = null;
      }
      pool.destroy();
      imagePoolRef.current = null;
    };
  }, [session, prefs.vmode, prefs.rot, loading, loadError, totalPages, markProgrammaticScroll]);

  const exitReader = useCallback(() => {
    if (standalone) {
      if (window.history.length > 1) {
        window.history.back();
      } else {
        window.location.href = '/';
      }
      return;
    }
    const fallback =
      session?.kind === 'zip' || session?.kind === 'dir'
        ? '#local'
        : session?.source === 'favorites'
          ? `#favorites${session.folderId ? `?folder_id=${encodeURIComponent(session.folderId)}` : ''}`
          : session?.albumId
            ? `#album/${encodeURIComponent(session.albumId)}`
            : '#home';
    navigateBackFromOverlay(fallback);
  }, [standalone, session]);

  // Random-Next handler
  const handleRandomNext = useCallback(async () => {
    if (!session || randomBusy) return;
    randomAbortRef.current?.abort();
    const controller = new AbortController();
    randomAbortRef.current = controller;
    setRandomBusy(true);

    // Only show a searching hint if probing takes noticeable time (e.g. online ranking/CDN)
    const slowHintTimer = setTimeout(() => {
      if (!controller.signal.aborted) {
        showToast('正在挑选下一本…', 'info', 4000);
      }
    }, 350);

    try {
      const target = await pickRandomReadableWork(
        {
          isStandalonePage: standalone,
          isLocal: session.kind === 'zip' || session.kind === 'dir',
          currentAlbumId: session.albumId,
          currentDir: session.dirName,
          source: session.source,
          folderId: session.folderId,
        },
        controller.signal
      );

      clearTimeout(slowHintTimer);
      if (controller.signal.aborted) return;

      if (!target) {
        showToast('没有找到能打开的作品', 'warning', 3200);
        return;
      }

      setMoreSheetOpen(false);
      if (standalone) {
        window.location.href = target.href;
      } else {
        navigate(target.href, { replace: true });
      }
    } catch (err) {
      clearTimeout(slowHintTimer);
      if (controller.signal.aborted || (err instanceof DOMException && err.name === 'AbortError')) {
        return;
      }
      showToast('没有找到能打开的作品', 'warning', 3200);
    } finally {
      clearTimeout(slowHintTimer);
      if (randomAbortRef.current === controller) {
        randomAbortRef.current = null;
      }
      setRandomBusy(false);
    }
  }, [session, randomBusy, standalone]);

  // Wheel turning in paged mode and zoom controls.
  const lastWheelTurnRef = useRef<number>(0);
  const handleViewportWheel = useCallback(
    (e: WheelEvent) => {
      if (e.ctrlKey || e.metaKey) {
        if (prefs.vmode !== 'scroll') {
          e.preventDefault();
          setZoom((z) => Math.min(3.5, Math.max(0.75, Number((z - Math.sign(e.deltaY) * 0.18).toFixed(2)))));
        }
        return;
      }

      if (prefs.vmode === 'scroll') return;
      if (zoom > 1.05 || prefs.fit === 'full') return; // Allow native scroll when zoomed in

      const vp = vpRef.current;
      if (vp && vp.scrollHeight > vp.clientHeight + 4) {
        const canScrollDown = vp.scrollTop + vp.clientHeight < vp.scrollHeight - 4;
        const canScrollUp = vp.scrollTop > 4;
        if ((e.deltaY > 0 && canScrollDown) || (e.deltaY < 0 && canScrollUp)) {
          return; // Finish scrolling the tall page before flipping to the next page
        }
      }

      if (Math.abs(e.deltaY) < Math.abs(e.deltaX) || Math.abs(e.deltaY) < 12) return;
      const now = performance.now();
      if (now - lastWheelTurnRef.current < 185) return;
      lastWheelTurnRef.current = now;

      if (e.deltaY > 0) stepForward();
      else stepBackward();
    },
    [prefs.vmode, prefs.fit, zoom, stepForward, stepBackward]
  );

  useEffect(() => {
    const viewport = vpRef.current;
    if (!viewport) return;
    viewport.addEventListener('wheel', handleViewportWheel, { passive: false });
    return () => viewport.removeEventListener('wheel', handleViewportWheel);
  }, [handleViewportWheel]);

  useEffect(() => {
    if (hudVisible) return;
    const focused = document.activeElement;
    if (focused instanceof HTMLInputElement && focused.type === 'range' &&
        readerRootRef.current?.contains(focused)) focused.blur();
  }, [hudVisible]);

  useEffect(() => () => {
    if (pendingCanvasClick.current !== null) clearTimeout(pendingCanvasClick.current);
    pendingCanvasClick.current = null;
  }, [session, prefs.vmode]);

  // Tap zones & drag-to-pan in single / spread mode
  const handleCanvasClick = useCallback(
    (e: React.MouseEvent<HTMLDivElement>) => {
      if (dragStateRef.current.moved) {
        dragStateRef.current.moved = false;
        return;
      }
      const target = e.target as HTMLElement;
      if (target.closest('button, a, input, select')) return;

      if (settingsOpen) {
        setSettingsOpen(false);
        return;
      }

      if (prefs.vmode === 'scroll') {
        toggleHudVisible();
        return;
      }

      const rect = e.currentTarget.getBoundingClientRect();
      const ratioX = (e.clientX - rect.left) / Math.max(1, rect.width);

      if (e.detail > 1) return;
      if (pendingCanvasClick.current !== null) clearTimeout(pendingCanvasClick.current);
      pendingCanvasClick.current = setTimeout(() => {
        pendingCanvasClick.current = null;
        if (ratioX >= 0.32 && ratioX <= 0.68) {
          toggleHudVisible();
          return;
        }
        if (zoom > 1.02) return;
        const advance = (ratioX > 0.68) === (prefs.direction !== 'rtl');
        if (advance) stepForward();
        else stepBackward();
      }, 220);
    },
    [settingsOpen, prefs.vmode, prefs.direction, zoom, stepForward, stepBackward, toggleHudVisible]
  );

  const handleMouseDown = (e: React.MouseEvent<HTMLDivElement>) => {
    if (prefs.vmode === 'scroll' || e.button !== 0) return;
    if ((e.target as HTMLElement).closest('button, a, input, select')) return;
    const vp = vpRef.current;
    if (!vp) return;
    if (vp.scrollWidth <= vp.clientWidth && vp.scrollHeight <= vp.clientHeight) return;

    e.preventDefault();
    dragStateRef.current = {
      active: true,
      moved: false,
      startX: e.clientX,
      startY: e.clientY,
      scrollLeft: vp.scrollLeft,
      scrollTop: vp.scrollTop,
    };
  };

  const handleMouseMove = (e: React.MouseEvent<HTMLDivElement>) => {
    const st = dragStateRef.current;
    if (!st.active || !vpRef.current) return;
    const dx = e.clientX - st.startX;
    const dy = e.clientY - st.startY;
    if (Math.abs(dx) > 5 || Math.abs(dy) > 5) {
      st.moved = true;
      vpRef.current.scrollLeft = st.scrollLeft - dx;
      vpRef.current.scrollTop = st.scrollTop - dy;
    }
  };

  const handleMouseUp = () => {
    dragStateRef.current.active = false;
  };

  // Touch swipe for single/spread
  const touchStartRef = useRef<{ x: number; y: number; t: number } | null>(null);
  const handleTouchStart = (e: React.TouchEvent<HTMLDivElement>) => {
    if (e.touches.length !== 1) {
      touchStartRef.current = null;
      return;
    }
    touchStartRef.current = {
      x: e.touches[0].clientX,
      y: e.touches[0].clientY,
      t: performance.now(),
    };
  };

  const handleTouchEnd = (e: React.TouchEvent<HTMLDivElement>) => {
    if (prefs.vmode === 'scroll' || zoom > 1.05 || !touchStartRef.current) return;
    if (e.changedTouches.length !== 1) return;
    const dx = e.changedTouches[0].clientX - touchStartRef.current.x;
    const dy = e.changedTouches[0].clientY - touchStartRef.current.y;
    const dt = performance.now() - touchStartRef.current.t;
    touchStartRef.current = null;

    if (dt < 500 && Math.abs(dx) > 52 && Math.abs(dx) > Math.abs(dy) * 1.4) {
      const isRtl = prefs.direction === 'rtl';
      if (dx < 0) {
        // Swipe left
        if (isRtl) stepBackward();
        else stepForward();
      } else {
        // Swipe right
        if (isRtl) stepForward();
        else stepBackward();
      }
    }
  };

  const handleDownloadChapter = useCallback(async () => {
    if (!session || session.kind !== 'online') return;
    try {
      await api.startPhotoDownload(session.currentChapterId);
      void refreshDownloads();
      showToast('当前章节已加入下载队列', 'success');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '加入下载失败', 'error');
    }
  }, [session]);

  const handleDeleteLocalBook = useCallback(async () => {
    if (!session || deleting || (session.kind !== 'zip' && session.kind !== 'dir')) return;
    if (!window.confirm(`确定要从磁盘永久删除《${session.bookTitle}》吗？`)) return;
    setDeleting(true);
    try {
      const res = await deleteLocalBooks([{ album_id: session.albumId, album_title: session.bookTitle }]);
      if (res.deleted_count > 0) {
        deletedSessionRef.current = session;
        showToast('本地藏书已删除', 'success');
        if (standalone) window.location.replace('/#local');
        else navigateBackFromOverlay('#local', (target) => target.page === 'local-detail' &&
          (target.param === session.albumId || target.param === session.dirName || target.param === session.bookTitle));
      } else {
        showToast(res.failed_items?.[0]?.reason || '删除失败', 'error');
      }
    } catch (err) {
      showToast(err instanceof Error ? err.message : '删除失败', 'error');
    } finally {
      setDeleting(false);
    }
  }, [session, deleting, standalone]);

  const toggleHairline = useCallback(() => {
    const next = !showHairline;
    setShowHairline(next);
    try {
      localStorage.setItem(HAIRLINE_KEY, next ? '1' : '0');
    } catch {
      // ignore
    }
  }, [showHairline]);

  const toggleFullscreen = useCallback(() => {
    if (!document.fullscreenElement) {
      void document.documentElement.requestFullscreen?.().catch(() => {});
    } else {
      void document.exitFullscreen?.().catch(() => {});
    }
  }, []);

  const openWorkDetail = useCallback(() => {
    if (session?.albumId && !standalone) {
      navigate(`#album/${encodeURIComponent(session.albumId)}`);
    }
  }, [session?.albumId, standalone]);

  const toggleChapters = useCallback(() => {
    if (!session?.chapters.length) return;
    setChaptersOpen((open) => !open);
    setSettingsOpen(false);
    setMoreSheetOpen(false);
  }, [session?.chapters.length]);

  const toggleSettings = useCallback(() => {
    setHudVisible(true);
    setSettingsOpen((open) => !open);
    setChaptersOpen(false);
    setMoreSheetOpen(false);
  }, []);

  const focusPanel = useCallback((panel: HTMLElement | null) => {
    panel?.focus({ preventScroll: true });
  }, []);

  const toggleMore = useCallback(() => {
    if (!session) return;
    setMoreSheetOpen((open) => !open);
    setChaptersOpen(false);
    setSettingsOpen(false);
  }, [session]);

  const changeFit = useCallback((fit: ReaderFitMode) => {
    if (prefs.vmode === 'scroll') return;
    updatePrefs({ fit });
    setZoom(1);
  }, [prefs.vmode, updatePrefs]);

  const rotate = useCallback((degrees: 90 | 270) => {
    updatePrefs({ rot: ((prefs.rot + degrees) % 360) as ReaderRotation });
  }, [prefs.rot, updatePrefs]);

  const toggleZoom = useCallback(() => {
    if (prefs.vmode !== 'scroll') setZoom((current) => current > 1.1 ? 1 : 2);
  }, [prefs.vmode]);

  useEffect(() => {
    const scrollMode = prefs.vmode === 'scroll';
    const sideways = prefs.rot === 90 || prefs.rot === 270;
    const inverted = prefs.rot === 90 || prefs.rot === 180;

    const changeMode = (mode: ReaderViewMode) => {
      if (document.activeElement instanceof HTMLInputElement && document.activeElement.type === 'range') {
        document.activeElement.blur();
      }
      updatePrefs({ vmode: mode });
      showToast(VIEW_MODE_LABELS[mode], 'info', 1600);
    };
    const selectChapter = (offset: -1 | 1) => {
      if (activeChapterIdx < 0) return;
      const chapter = session?.chapters[activeChapterIdx + offset];
      if (chapter) switchChapter(chapter.id);
    };
    const retry = () => {
      if (loadError) {
        setReloadSeq((n) => n + 1);
        return;
      }
      const stage = scrollMode
        ? vpRef.current?.querySelector(`.spage[data-pg="${curPgRef.current}"]`)
        : vpRef.current;
      stage?.querySelectorAll<HTMLButtonElement>('.reader-retry').forEach((button) => button.click());
    };
    const pan = (left: number, top: number) => {
      if (!scrollMode && !settingsOpen && !chaptersOpen && !moreSheetOpen) {
        vpRef.current?.scrollBy({ left, top, behavior: 'instant' });
      }
    };

    const commands: Record<Exclude<ReaderShortcutAction, ReaderNavigationAction>, () => void> = {
      previousPage: stepBackward,
      nextPage: stepForward,
      firstPage: () => jumpToPage(0),
      lastPage: () => jumpToPage(totalPages - 1),
      progress: () => {
        if (!progressRef.current || progressRef.current.disabled) return;
        cancelAutoHide();
        setHudVisible(true);
        progressRef.current.focus();
      },
      previousChapter: () => selectChapter(-1),
      nextChapter: () => selectChapter(1),
      chapters: toggleChapters,
      cycleMode: () => changeMode(VIEW_MODES[(VIEW_MODES.indexOf(prefs.vmode) + 1) % VIEW_MODES.length]),
      single: () => changeMode('page'),
      spread: () => changeMode('spread'),
      scroll: () => changeMode('scroll'),
      direction: () => {
        const direction = prefs.direction === 'ltr' ? 'rtl' : 'ltr';
        updatePrefs({ direction });
        showToast(direction === 'rtl' ? '日漫右翻 (右 → 左)' : '标准左翻 (左 → 右)', 'info', 1600);
      },
      cover: () => {
        if (prefs.vmode !== 'spread') return;
        updatePrefs({ coverOffset: !prefs.coverOffset });
        showToast(prefs.coverOffset ? '已关闭封面单置' : '已开启封面单置', 'info', 1600);
      },
      seamless: () => {
        if (scrollMode) updatePrefs({ showScrollPageGaps: !prefs.showScrollPageGaps });
      },
      cycleFit: () => {
        if (scrollMode) {
          setReadingWidthSmooth(100);
          showToast('卷轴宽度已重置为 100%', 'info', 1400);
        } else {
          const index = FIT_MODES.findIndex(({ id }) => id === prefs.fit);
          changeFit(FIT_MODES[(index + 1) % FIT_MODES.length].id);
        }
      },
      fitContain: () => changeFit('contain'),
      fitWidth: () => changeFit('width'),
      fitHeight: () => changeFit('height'),
      fitFull: () => changeFit('full'),
      zoomOut: () => {
        if (scrollMode) setReadingWidthSmooth(prefs.readingWidth - 10);
        else setZoom((current) => Math.max(0.75, Number((current - 0.25).toFixed(2))));
      },
      zoomIn: () => {
        if (scrollMode) setReadingWidthSmooth(prefs.readingWidth + 10);
        else setZoom((current) => Math.min(3.5, Number((current + 0.25).toFixed(2))));
      },
      resetZoom: () => {
        if (scrollMode) setReadingWidthSmooth(100);
        else setZoom(1);
      },
      toggleZoom,
      panUp: () => pan(0, -80),
      panDown: () => pan(0, 80),
      panLeft: () => pan(-80, 0),
      panRight: () => pan(80, 0),
      rotateLeft: () => rotate(270),
      rotateRight: () => rotate(90),
      settings: toggleSettings,
      hud: toggleHudVisible,
      autoHide: () => updatePrefs({ autoHideHud: !prefs.autoHideHud }),
      hairline: toggleHairline,
      canvas: () => {
        const index = CANVAS_OPTIONS.findIndex(({ id }) => id === theme.canvasMode);
        setReaderCanvasMode(CANVAS_OPTIONS[(index + 1) % CANVAS_OPTIONS.length].id);
      },
      fullscreen: toggleFullscreen,
      more: toggleMore,
      download: handleDownloadChapter,
      random: () => {
        if (session && session.kind !== 'edition') void handleRandomNext();
      },
      detail: openWorkDetail,
      retry,
      delete: handleDeleteLocalBook,
      exit: () => {
        if (chaptersOpen) setChaptersOpen(false);
        else if (settingsOpen) setSettingsOpen(false);
        else if (moreSheetOpen) setMoreSheetOpen(false);
        else if (document.fullscreenElement) toggleFullscreen();
        else exitReader();
      },
    };

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.ctrlKey || event.metaKey || event.altKey) return;
      const action = getReaderShortcut(event);
      if (!action) return;

      const target = event.target instanceof HTMLElement ? event.target : null;
      const range = target instanceof HTMLInputElement && target.type === 'range';
      const nativeNavigation = ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End', 'PageUp', 'PageDown']
        .includes(event.key) && !event.shiftKey;
      if (range && nativeNavigation) return;
      if (target?.isContentEditable || target?.matches('input:not([type="range"]), select, textarea') ||
          (range && action === 'exit')) {
        if (action === 'exit') target.blur();
        return;
      }
      if (event.key === ' ' && target?.closest('button:focus-visible, a:focus-visible')) return;
      if (target?.id === 'settings-popover' && (nativeNavigation || event.key === ' ')) return;

      if (isReaderNavigationAction(action)) {
        const direction = NAVIGATION_DIRECTIONS[action];
        const horizontalKey = action === 'left' || action === 'right';
        const space = action === 'forwardSpace' || action === 'backSpace';
        if (scrollMode) {
          if (!space && sideways !== horizontalKey) return;
          event.preventDefault();
          if (event.repeat) return;
          scrollKeyRef.current = event.code || event.key;
          scrollMotionRef.current?.press(inverted ? (direction === 1 ? -1 : 1) : direction);
        } else if (action !== 'scrollBack' && action !== 'scrollForward') {
          event.preventDefault();
          if ((direction === 1) !== (horizontalKey && prefs.direction === 'rtl')) stepForward();
          else stepBackward();
        }
        return;
      }

      event.preventDefault();
      if (!event.repeat || action.startsWith('pan') || action === 'zoomIn' || action === 'zoomOut') {
        commands[action]();
      }
    };

    const onKeyUp = (event: KeyboardEvent) => {
      if (scrollKeyRef.current !== (event.code || event.key)) return;
      scrollKeyRef.current = null;
      scrollMotionRef.current?.release();
    };
    const onBlur = () => {
      scrollKeyRef.current = null;
      scrollMotionRef.current?.stop();
    };

    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('keyup', onKeyUp);
    window.addEventListener('blur', onBlur);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('keyup', onKeyUp);
      window.removeEventListener('blur', onBlur);
    };
  }, [
    prefs, session, activeChapterIdx, totalPages, loadError, theme.canvasMode,
    chaptersOpen, settingsOpen, moreSheetOpen, exitReader, switchChapter, jumpToPage,
    stepForward, stepBackward, updatePrefs, setReadingWidthSmooth, changeFit, rotate,
    toggleZoom, toggleChapters, toggleSettings, toggleMore, toggleHudVisible, toggleHairline,
    toggleFullscreen, cancelAutoHide, handleDownloadChapter, handleRandomNext, openWorkDetail,
    handleDeleteLocalBook,
  ]);

  const handlePageMeasured = useCallback((pgIdx: number, w: number, h: number) => {
    setPageDims((prev) =>
      prev[pgIdx]?.w === w && prev[pgIdx]?.h === h ? prev : { ...prev, [pgIdx]: { w, h } }
    );
  }, []);

  // Page label string (exact format '2 / 3' expected by tests & clean monograph UI)
  const pageLabelText = useMemo(() => {
    if (totalPages <= 0) return '0 / 0';
    if (prefs.vmode === 'spread' && activeSpread && activeSpread.isDouble) {
      return `${activeSpread.startPage + 1}-${activeSpread.endPage + 1} / ${totalPages}`;
    }
    return `${safeCurPg + 1} / ${totalPages}`;
  }, [totalPages, prefs.vmode, activeSpread, safeCurPg]);

  const atFirstPage =
    prefs.vmode === 'spread' && activeSpread ? activeSpreadIdx <= 0 : safeCurPg <= 0;
  const atLastPage =
    prefs.vmode === 'spread' && activeSpread
      ? activeSpreadIdx >= spreadGroups.length - 1
      : safeCurPg >= totalPages - 1;

  const progressRatio = totalPages > 1 ? (safeCurPg / (totalPages - 1)) * 100 : 100;

  // Scroll cross-axis dimension
  const scrollCrossAxisPx = useMemo(() => {
    const sideways = prefs.rot === 90 || prefs.rot === 270;
    const crossVp = sideways ? viewportSize.h : viewportSize.w;
    return computeScrollCrossSize(crossVp, prefs.readingWidth);
  }, [prefs.rot, prefs.readingWidth, viewportSize]);

  const scrollGeometry = useRef<{
    dims: typeof pageDims;
    session: ResolvedBookSession | null;
    crossSize: number;
    rotation: ReaderRotation;
  } | null>(null);

  useLayoutEffect(() => {
    const previous = scrollGeometry.current;
    scrollGeometry.current = { dims: pageDims, session, crossSize: scrollCrossAxisPx, rotation: prefs.rot };
    const viewport = vpRef.current;
    if (!previous || !viewport || loading || prefs.vmode !== 'scroll' || previous.session !== session ||
        previous.rotation !== prefs.rot || previous.crossSize !== scrollCrossAxisPx) return;
    const sideways = prefs.rot === 90 || prefs.rot === 270;
    const reverse = prefs.rot === 90 || prefs.rot === 180;
    const current = curPgRef.current;
    let shift = 0;
    for (const [key, dimension] of Object.entries(pageDims)) {
      const index = Number(key);
      if (reverse ? index <= current : index >= current) continue;
      const old = previous.dims[index];
      if (old === dimension) continue;
      const geometry = (dim: { w: number; h: number }) => computeScrollPageGeometry({
        naturalWidth: dim.w, naturalHeight: dim.h, crossSize: scrollCrossAxisPx, rotation: prefs.rot,
      });
      const before = geometry(old || { w: 800, h: 1130 });
      const after = geometry(dimension);
      shift += sideways ? after.outerWidth - before.outerWidth : after.outerHeight - before.outerHeight;
    }
    if (shift) {
      const position = sideways ? viewport.scrollLeft : viewport.scrollTop;
      markProgrammaticScroll();
      if (sideways) viewport.scrollLeft += shift;
      else viewport.scrollTop += shift;
      const adjusted = sideways ? viewport.scrollLeft : viewport.scrollTop;
      scrollMotionRef.current?.shift(adjusted - position);
      if (pinnedPageRef.current && Math.abs(position - pinnedPageRef.current.position) <= 1) {
        pinnedPageRef.current.position = adjusted;
      }
    }
  }, [pageDims, session, loading, prefs.vmode, prefs.rot, scrollCrossAxisPx, markProgrammaticScroll]);

  return (
    <div
      ref={readerRootRef}
      className={`folio-reader mode-${prefs.vmode} rot-${prefs.rot} dir-${prefs.direction} ${
        cursorHidden ? 'cursor-hidden' : ''
      }`}
      data-canvas={theme.resolvedCanvas}
      onMouseMove={handleReaderMouseMove}
      onMouseDown={revealCursorAndScheduleHide}
      onMouseLeave={handleReaderMouseLeave}
    >
      {/* Whisper-thin bottom progress hairline */}
      {showHairline && totalPages > 0 && (
        <div id="hud-hairline" aria-hidden="true">
          <div
            id="hud-hairline-fill"
            style={{ width: `${Math.min(100, Math.max(0, progressRatio))}%` }}
          />
        </div>
      )}

      {/* Top Floating Lacquer HUD */}
      <header
        id="toolbar"
        className={`reader-hud-top ${hudVisible ? 'visible' : 'hidden'}`}
        role="toolbar"
        aria-label="阅读工具"
        onMouseEnter={handleHudMouseEnter}
        onMouseLeave={handleHudMouseLeave}
        onPointerDown={handleHudPointerDown}
      >
        <div className="reader-hud-left">
          <button
            type="button"
            id="btn-back"
            className="reader-icon-btn"
            onClick={exitReader}
            title="返回 (Esc)"
            aria-label="返回"
          >
            <ArrowLeft size={18} />
          </button>

          {session && session.chapters.length > 0 && (
            <button
              type="button"
              id="btn-chap"
              className={`reader-icon-btn ${chaptersOpen ? 'active' : ''}`}
              onClick={toggleChapters}
              title="章节目录 (C)"
              aria-label="章节目录"
            >
              <List size={18} />
            </button>
          )}

          <div className="reader-title-stack">
            <span className="reader-title-main" id="ttl">
              {loading ? '正在展卷…' : session?.chapterTitle || '阅读器'}
            </span>
            {session && (
              <span className="reader-source-tag">
                {session.kind === 'zip'
                  ? '本地归档 · ZIP'
                  : session.kind === 'dir'
                    ? '本地书卷 · 目录'
                    : session.kind === 'edition'
                      ? '典藏特刊'
                      : '在线流式'}
              </span>
            )}
          </div>
        </div>

        <div className="reader-hud-right">
          <span className="reader-pg-pill" id="pg-label">
            {pageLabelText}
          </span>

          {session?.kind === 'online' && (
            <button
              type="button"
              id="btn-dl"
              className="reader-icon-btn accent"
              onClick={handleDownloadChapter}
              title="下载当前章节 (L)"
              aria-label="下载当前章节"
            >
              <Download size={17} />
            </button>
          )}

          {session && session.kind !== 'edition' && (
            <button
              type="button"
              id="btn-random"
              className="reader-icon-btn desktop-only"
              disabled={randomBusy}
              onClick={handleRandomNext}
              title="随机下一本 (N)"
              aria-label="随机下一本"
            >
              <Shuffle size={17} className={randomBusy ? 'spin-slow' : ''} />
            </button>
          )}

          {session?.albumId && !standalone && (
            <button
              type="button"
              id="btn-detail"
              className="reader-icon-btn desktop-only"
              onClick={openWorkDetail}
              title="查看作品典藏页 (T)"
              aria-label="查看作品典藏页"
            >
              <ExternalLink size={17} />
            </button>
          )}

          <button
            type="button"
            className="reader-icon-btn desktop-only"
            onClick={toggleFullscreen}
            title="切换全屏 (V)"
            aria-label="切换全屏"
          >
            <Maximize2 size={16} />
          </button>

          <button
            type="button"
            id="btn-rsettings"
            className={`reader-icon-btn ${settingsOpen ? 'active' : ''}`}
            onClick={toggleSettings}
            title="画布与阅读设定 (?)"
            aria-label="画布与阅读设定"
          >
            <SlidersHorizontal size={17} />
          </button>

          {(session?.kind === 'zip' || session?.kind === 'dir') && (
            <button
              type="button"
              id="btn-del"
              className="reader-icon-btn danger desktop-only"
              disabled={deleting}
              onClick={handleDeleteLocalBook}
              title="删除本地藏书 (Shift+Delete)"
              aria-label="删除本地藏书"
            >
              <Trash2 size={17} />
            </button>
          )}

          <button
            type="button"
            id="btn-more"
            className="reader-icon-btn mobile-only"
            onClick={toggleMore}
            title="更多操作 (U)"
            aria-label="更多操作"
          >
            <MoreHorizontal size={18} />
          </button>
        </div>
      </header>

      {/* Reader Appearance & Keymap Popover */}
      {settingsOpen && (
        <div
          id="settings-popover"
          className="reader-popover"
          ref={focusPanel}
          tabIndex={0}
          role="dialog"
          aria-label="阅读外观与快捷键"
        >
          <div className="reader-pop-section">
            <div className="reader-pop-heading">画布底色 · CANVAS</div>
            <div className="reader-swatch-grid">
              {CANVAS_OPTIONS.map((sw) => {
                const selected = theme.canvasMode === sw.id;
                return (
                  <button
                    key={sw.id}
                    type="button"
                    data-canvas={sw.id}
                    aria-pressed={selected}
                    className={`reader-swatch-btn ${selected ? 'active' : ''}`}
                    onClick={() => setReaderCanvasMode(sw.id)}
                  >
                    <span
                      className="swatch-circle"
                      style={sw.color ? { background: sw.color } : undefined}
                    />
                    <span>{sw.label}</span>
                  </button>
                );
              })}
            </div>
          </div>

          <div className="reader-pop-section">
            <div className="reader-pop-heading">翻页方向与装帧 · BINDING</div>
            <div className="reader-seg-row">
              <button
                type="button"
                className={`reader-seg-btn ${prefs.direction === 'ltr' ? 'active' : ''}`}
                onClick={() => updatePrefs({ direction: 'ltr' })}
              >
                标准左翻 (L→R)
              </button>
              <button
                type="button"
                className={`reader-seg-btn ${prefs.direction === 'rtl' ? 'active' : ''}`}
                onClick={() => updatePrefs({ direction: 'rtl' })}
              >
                日漫右翻 (R→L)
              </button>
            </div>

            {prefs.vmode === 'spread' && (
              <div className="reader-toggle-line">
                <span>首页封面独立单置 (O)</span>
                <button
                  type="button"
                  className={`folio-switch ${prefs.coverOffset ? 'on' : ''}`}
                  aria-pressed={prefs.coverOffset}
                  onClick={() => updatePrefs({ coverOffset: !prefs.coverOffset })}
                >
                  <i />
                </button>
              </div>
            )}

            {prefs.vmode === 'scroll' && (
              <div className="reader-toggle-line">
                <span>条漫紧凑无缝拼接 (G)</span>
                <button
                  type="button"
                  className={`folio-switch ${prefs.showScrollPageGaps ? '' : 'on'}`}
                  aria-pressed={!prefs.showScrollPageGaps}
                  onClick={() => updatePrefs({ showScrollPageGaps: !prefs.showScrollPageGaps })}
                >
                  <i />
                </button>
              </div>
            )}

            <div className="reader-toggle-line">
              <span>阅读时自动隐藏工具栏</span>
              <button
                type="button"
                id="toggle-autohide-btn"
                className={`folio-switch ${prefs.autoHideHud ? 'on' : ''}`}
                aria-pressed={prefs.autoHideHud}
                aria-label="阅读时自动隐藏工具栏"
                aria-keyshortcuts="A"
                onClick={() => updatePrefs({ autoHideHud: !prefs.autoHideHud })}
              >
                <i />
              </button>
            </div>

            <div className="reader-toggle-line">
              <span>底部极细进度发丝线</span>
              <button
                type="button"
                id="toggle-hairline-btn"
                className={`folio-switch ${showHairline ? 'on' : ''}`}
                aria-pressed={showHairline}
                aria-label="显示底部进度细线"
                aria-keyshortcuts="I"
                onClick={toggleHairline}
              >
                <i />
              </button>
            </div>
          </div>

          <section className="reader-pop-section" aria-labelledby="reader-shortcuts-heading">
            <h3 id="reader-shortcuts-heading" className="reader-pop-heading">快捷键说明</h3>
            <p className="reader-keyboard-tip">
              用 <kbd>Tab</kbd> / <kbd>Shift+Tab</kbd> 选择按钮或章节，
              按 <kbd>Enter</kbd> 或 <kbd>Space</kbd> 确认。滑块可用方向键微调，按 <kbd>Esc</kbd> 离开滑块。
            </p>
            {readerShortcutGroups.map((group) => (
              <div key={group.label} className="reader-keyboard-group">
                <h4>{group.label}</h4>
                <ul className="reader-kbd-list">
                  {group.shortcuts.map(({ action, keys, label }) => (
                    <li key={action}>
                      <span className="kbd-keys">
                        {keys.map((key) => <kbd key={key}>{formatReaderShortcut(key)}</kbd>)}
                      </span>
                      <span>{label}</span>
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </section>
        </div>
      )}

      {/* Main Reading Viewport Canvas */}
      <div
        id="vp"
        ref={vpRef}
        role="region"
        aria-label="漫画阅读区域"
        className={`reader-viewport ${
          prefs.vmode === 'scroll'
            ? `is-scroll ${prefs.showScrollPageGaps ? '' : 'seamless'} ${
                prefs.rot === 90 || prefs.rot === 270 ? 'horizontal' : 'vertical'
              }`
            : 'is-paged'
        } ${zoom > 1.02 ? 'is-zoomed' : ''}`}
        onClick={handleCanvasClick}
        onScroll={handleViewportScroll}
        onMouseDown={handleMouseDown}
        onMouseMove={handleMouseMove}
        onMouseUp={handleMouseUp}
        onMouseLeave={handleMouseUp}
        onTouchStart={handleTouchStart}
        onTouchEnd={handleTouchEnd}
        onDoubleClick={(e) => {
          if (prefs.vmode === 'scroll') return;
          if ((e.target as HTMLElement).closest('button, a, input, select')) return;
          if (pendingCanvasClick.current !== null) clearTimeout(pendingCanvasClick.current);
          pendingCanvasClick.current = null;
          toggleZoom();
        }}
      >
        {loading && (
          <div className="reader-state-center">
            <div className="folio-spinner" />
            <p>正在装帧画页…</p>
          </div>
        )}

        {!loading && loadError && (
          <div className="reader-state-center error">
            <p className="reader-err-title">画卷未能展开</p>
            <p className="reader-err-sub">{loadError}</p>
            <div className="reader-err-actions">
              <button
                type="button"
                className="folio-btn subtle"
                onClick={(e) => {
                  e.stopPropagation();
                  setReloadSeq((n) => n + 1);
                }}
              >
                <RefreshCw size={14} /> 重新加载
              </button>
              <button type="button" className="folio-btn primary" onClick={exitReader}>
                返回书房
              </button>
            </div>
          </div>
        )}

        {/* SINGLE PAGE MODE */}
        {!loading && !loadError && session && prefs.vmode === 'page' && totalPages > 0 && (
          <SinglePageStage
            key={`${session.storageKey}:${session.currentChapterId}:${safeCurPg}`}
            pageIndex={safeCurPg}
            url={session.pageUrls[safeCurPg]}
            fit={prefs.fit}
            rotation={prefs.rot}
            zoom={zoom}
            viewportWidth={viewportSize.w}
            viewportHeight={viewportSize.h}
            knownDim={pageDims[safeCurPg]}
            singleLoading={singleLoading}
            setSingleLoading={setSingleLoading}
            onMeasured={handlePageMeasured}
          />
        )}

        {/* DOUBLE-PAGE SPREAD MONOGRAPH MODE */}
        {!loading && !loadError && session && prefs.vmode === 'spread' && activeSpread && (
          <SpreadPageStage
            key={`${session.storageKey}:${session.currentChapterId}:spread:${activeSpread.startPage}-${activeSpread.endPage}:${prefs.direction}`}
            pages={orderSpreadVisualPages(activeSpread.pages, prefs.direction)}
            pageUrls={session.pageUrls}
            pageDims={pageDims}
            fit={prefs.fit}
            rotation={prefs.rot}
            zoom={zoom}
            viewportWidth={viewportSize.w}
            viewportHeight={viewportSize.h}
            onMeasured={handlePageMeasured}
          />
        )}

        {/* CONTINUOUS SCROLL MODE */}
        {!loading && !loadError && session && prefs.vmode === 'scroll' && totalPages > 0 && (
          <div
            key={`${session.storageKey}:${session.currentChapterId}`}
            className={`reader-scroll-track ${
              prefs.rot === 90 ? 'rtl-row' : prefs.rot === 180 ? 'invert-col' : ''
            }`}
          >
            {session.pageUrls.map((_, idx) => {
              const dim = pageDims[idx] || { w: 800, h: 1130 };
              const box = computeScrollPageGeometry({
                naturalWidth: dim.w,
                naturalHeight: dim.h,
                crossSize: scrollCrossAxisPx,
                rotation: prefs.rot,
              });
              const isFailed = failedPages.has(idx);

              return (
                <div
                  key={idx}
                  className={`spage ${isFailed ? 'has-error' : ''}`}
                  data-pg={idx}
                  style={{
                    width: `${box.outerWidth}px`,
                    height: `${box.outerHeight}px`,
                    order: prefs.rot === 90 ? totalPages - idx : undefined,
                  }}
                >
                  <img
                    ref={(el) => {
                      if (el) imgElsRef.current.set(idx, el);
                      else imgElsRef.current.delete(idx);
                    }}
                    alt={`第 ${idx + 1} 页`}
                    decoding="async"
                    draggable={false}
                    style={{
                      width: `${box.imgWidth}px`,
                      height: `${box.imgHeight}px`,
                      transform: prefs.rot ? `rotate(${prefs.rot}deg)` : undefined,
                    }}
                  />
                  <span className="spage-num-watermark" aria-hidden="true">
                    {idx + 1}
                  </span>
                  {isFailed && (
                    <div className="spage-error-overlay">
                      <span>第 {idx + 1} 页加载受阻</span>
                      <button
                        type="button"
                        className="reader-retry"
                        onClick={(e) => {
                          e.stopPropagation();
                          setFailedPages((prev) => {
                            const next = new Set(prev);
                            next.delete(idx);
                            return next;
                          });
                          imagePoolRef.current?.retryPage(idx, 0);
                        }}
                      >
                        <RefreshCw size={14} /> 重试此页
                      </button>
                    </div>
                  )}
                </div>
              );
            })}

            {/* End-of-chapter curtain */}
            {(hasPrevChapter || hasNextChapter) && (
              <div className="reader-scroll-curtain">
                {hasPrevChapter && (
                  <button
                    type="button"
                    className="folio-btn subtle"
                    onClick={(e) => {
                      e.stopPropagation();
                      switchChapter(session.chapters[activeChapterIdx - 1].id);
                    }}
                  >
                    ← 上一章
                  </button>
                )}
                {hasNextChapter && (
                  <button
                    type="button"
                    className="folio-btn primary"
                    onClick={(e) => {
                      e.stopPropagation();
                      switchChapter(session.chapters[activeChapterIdx + 1].id);
                    }}
                  >
                    继续阅读下一章 →
                  </button>
                )}
              </div>
            )}
          </div>
        )}
      </div>

      {/* Bottom Floating Control Dock */}
      <footer
        id="bottombar"
        className={`reader-hud-bottom ${hudVisible ? 'visible' : 'hidden'}`}
        role="toolbar"
        aria-label="翻页与显示设置"
        onMouseEnter={handleHudMouseEnter}
        onMouseLeave={handleHudMouseLeave}
        onPointerDown={handleHudPointerDown}
      >
        <div className="reader-scrubber-row">
          <input
            ref={progressRef}
            id="reader-progress"
            type="range"
            min={1}
            max={Math.max(1, totalPages)}
            value={Math.min(Math.max(1, totalPages), safeCurPg + 1)}
            disabled={totalPages <= 1}
            aria-label="阅读进度"
            aria-keyshortcuts="P"
            aria-valuetext={`第 ${safeCurPg + 1} 页，共 ${Math.max(1, totalPages)} 页`}
            style={{
              direction: prefs.vmode !== 'scroll' && prefs.direction === 'rtl' ? 'rtl' : 'ltr',
            }}
            onPointerUp={(e) => e.currentTarget.blur()}
            onChange={(e) => jumpToPage(Number(e.target.value) - 1)}
          />
        </div>

        <div className="reader-dock-controls">
          {/* Page stepper */}
          <div className="reader-dock-group">
            <button
              type="button"
              id="btn-prev"
              className="reader-dock-btn"
              disabled={atFirstPage && !hasPrevChapter}
              onClick={stepBackward}
              title="上一页 (,)"
            >
              ‹
            </button>
            <span className="reader-dock-counter">{pageLabelText}</span>
            <button
              type="button"
              id="btn-next"
              className="reader-dock-btn"
              disabled={atLastPage && !hasNextChapter}
              onClick={stepForward}
              title="下一页 (.)"
            >
              ›
            </button>
          </div>

          <span className="reader-dock-sep" />

          {/* Fit / Zoom / Width controls — strictly fixed geometry so buttons NEVER shift under pointer */}
          {prefs.vmode !== 'scroll' ? (
            <div className="reader-dock-group" id="page-fit-controls">
              {FIT_MODES.map((f) => (
                <button
                  key={f.id}
                  type="button"
                  className={`reader-dock-pill ${prefs.fit === f.id && zoom === 1 ? 'active' : ''}`}
                  onClick={() => changeFit(f.id)}
                  title={`${f.label} (${f.key})`}
                >
                  {f.label}
                </button>
              ))}

              <div className="reader-stepper-capsule desktop-only" aria-label="缩放比例调节">
                <button
                  type="button"
                  id="reader-zoom-out"
                  className="reader-stepper-btn"
                  disabled={zoom <= 0.75}
                  onClick={() => setZoom((z) => Math.max(0.75, Number((z - 0.25).toFixed(2))))}
                  title="缩小 (-)"
                  aria-label="缩小"
                >
                  <ZoomOut size={13} />
                </button>
                <button
                  type="button"
                  id="reader-zoom-reset"
                  className={`reader-stepper-readout ${zoom !== 1 ? 'is-modified' : ''}`}
                  onClick={() => setZoom(1)}
                  title="点击重置 100% (0)"
                  aria-label={`当前缩放 ${Math.round(zoom * 100)}%，点击重置`}
                >
                  {Math.round(zoom * 100)}%
                </button>
                <button
                  type="button"
                  id="reader-zoom-in"
                  className="reader-stepper-btn"
                  disabled={zoom >= 3.5}
                  onClick={() => setZoom((z) => Math.min(3.5, Number((z + 0.25).toFixed(2))))}
                  title="放大 (+)"
                  aria-label="放大"
                >
                  <ZoomIn size={13} />
                </button>
              </div>
            </div>
          ) : (
            <div className="reader-dock-group reader-width-bar" id="reader-width-controls">
              <div className="reader-stepper-capsule" aria-label="漫画画幅宽度调节">
                <button
                  type="button"
                  id="reader-width-less"
                  className="reader-stepper-btn"
                  disabled={prefs.readingWidth <= 40}
                  onClick={() => setReadingWidthSmooth(prefs.readingWidth - 10)}
                  title="收窄画幅 (-)"
                  aria-label="收窄画幅"
                >
                  −
                </button>
                <input
                  id="reader-width"
                  type="range"
                  min={40}
                  max={200}
                  step={5}
                  value={prefs.readingWidth}
                  className="reader-width-slider"
                  aria-label="漫画画幅宽度"
                  aria-valuetext={`${prefs.readingWidth}%`}
                  onPointerUp={(e) => e.currentTarget.blur()}
                  onChange={(e) => setReadingWidthSmooth(Number(e.target.value))}
                />
                <button
                  type="button"
                  id="reader-width-more"
                  className="reader-stepper-btn"
                  disabled={prefs.readingWidth >= 200}
                  onClick={() => setReadingWidthSmooth(prefs.readingWidth + 10)}
                  title="拓宽画幅 (+)"
                  aria-label="拓宽画幅"
                >
                  ＋
                </button>
              </div>
              <button
                type="button"
                id="reader-width-reset"
                className={`reader-stepper-readout standalone ${
                  prefs.readingWidth !== 100 ? 'is-modified' : ''
                }`}
                onClick={() => setReadingWidthSmooth(100)}
                title="点击重置 100% (0 / F)"
              >
                <span id="reader-width-value">{prefs.readingWidth}%</span>
              </button>
            </div>
          )}

          <span className="reader-dock-sep desktop-only" />

          {/* Rotation */}
          <div className="reader-dock-group desktop-only">
            <button
              type="button"
              className="reader-dock-btn"
              onClick={() => rotate(270)}
              title="逆时针旋转 90° (Shift+R)"
            >
              <RotateCcw size={14} />
            </button>
            <button
              type="button"
              className="reader-dock-btn"
              onClick={() => rotate(90)}
              title="顺时针旋转 90° (R)"
            >
              <RotateCw size={14} />
            </button>
          </div>

          <span className="reader-dock-sep" />

          {/* Mode selector: Single / Spread / Scroll */}
          <div className="reader-dock-group">
            <button
              type="button"
              className={`reader-dock-pill ${prefs.vmode === 'page' ? 'active' : ''}`}
              onClick={() => updatePrefs({ vmode: 'page' })}
              title="单页模式 (1)"
            >
              <BookOpen size={13} />
              <span>单页</span>
            </button>
            <button
              type="button"
              className={`reader-dock-pill desktop-only ${prefs.vmode === 'spread' ? 'active' : ''}`}
              onClick={() => updatePrefs({ vmode: 'spread' })}
              title="双页画册对开 (2)"
            >
              <Columns2 size={13} />
              <span>双页</span>
            </button>
            <button
              type="button"
              className={`reader-dock-pill ${prefs.vmode === 'scroll' ? 'active' : ''}`}
              onClick={() => updatePrefs({ vmode: 'scroll' })}
              title="连续卷轴模式 (3)"
            >
              <ScrollText size={13} />
              <span>卷轴</span>
            </button>
          </div>
        </div>
      </footer>

      {/* Chapter Drawer */}
      {chaptersOpen && session && (
        <div
          className="chap-overlay"
          onClick={(e) => {
            if (e.target === e.currentTarget) setChaptersOpen(false);
          }}
        >
          <aside className="reader-chap-drawer" ref={focusPanel} tabIndex={-1} role="dialog" aria-label="章节目录">
            <header className="reader-chap-header">
              <div>
                <p className="colophon-kicker">CHAPTER INDEX</p>
                <h3>{session.bookTitle}</h3>
              </div>
              <button
                type="button"
                className="reader-icon-btn"
                onClick={() => setChaptersOpen(false)}
                aria-label="关闭章节目录"
              >
                ✕
              </button>
            </header>
            <div className="reader-chap-list">
              {session.chapters.map((ch) => {
                const isCurrent = ch.id === session.currentChapterId;
                return (
                  <button
                    key={ch.id}
                    type="button"
                    className={`reader-chap-item ${isCurrent ? 'active' : ''}`}
                    onClick={() => switchChapter(ch.id)}
                  >
                    <span>{ch.label}</span>
                    {isCurrent && <span className="chap-active-dot">当前</span>}
                  </button>
                );
              })}
            </div>
          </aside>
        </div>
      )}

      {/* Mobile More Actions Sheet */}
      {moreSheetOpen && session && (
        <div
          className="chap-overlay"
          onClick={(e) => {
            if (e.target === e.currentTarget) setMoreSheetOpen(false);
          }}
        >
          <div id="more-sheet" className="reader-more-sheet" ref={focusPanel} tabIndex={-1} role="dialog" aria-label="更多操作">
            {session.kind !== 'edition' && (
              <button
                type="button"
                data-action="random"
                disabled={randomBusy}
                className="reader-sheet-item"
                onClick={handleRandomNext}
              >
                <Shuffle size={16} />
                <span>{randomBusy ? '正在挑选作品…' : '随机翻阅下一本'}</span>
              </button>
            )}
            <button
              type="button"
              className="reader-sheet-item"
              onClick={() => {
                updatePrefs({ direction: prefs.direction === 'ltr' ? 'rtl' : 'ltr' });
                setMoreSheetOpen(false);
              }}
            >
              <Columns2 size={16} />
              <span>切换为{prefs.direction === 'ltr' ? '日漫右翻' : '标准左翻'}</span>
            </button>
            {session.albumId && !standalone && (
              <button
                type="button"
                className="reader-sheet-item"
                onClick={() => {
                  setMoreSheetOpen(false);
                  openWorkDetail();
                }}
              >
                <ExternalLink size={16} />
                <span>查看作品详情</span>
              </button>
            )}
            {(session.kind === 'zip' || session.kind === 'dir') && (
              <button
                type="button"
                className="reader-sheet-item danger"
                disabled={deleting}
                onClick={() => {
                  setMoreSheetOpen(false);
                  void handleDeleteLocalBook();
                }}
              >
                <Trash2 size={16} />
                <span>删除本地藏书</span>
              </button>
            )}
          </div>
        </div>
      )}

      {/* Standalone / Reader Toast Mirror (`#toast` for reader E2E feedback) */}
      <div
        id="toast"
        className={`reader-toast ${toasts.length > 0 ? 'show' : ''}`}
        role="status"
        aria-live="polite"
      >
        {toasts[toasts.length - 1]?.message || ''}
      </div>
    </div>
  );
};

/* ---------- Sub-Stage: Single Page ---------- */
interface SinglePageStageProps {
  pageIndex: number;
  url: string;
  fit: ReaderFitMode;
  rotation: ReaderRotation;
  zoom: number;
  viewportWidth: number;
  viewportHeight: number;
  knownDim?: { w: number; h: number };
  singleLoading: boolean;
  setSingleLoading: (v: boolean) => void;
  onMeasured: (pgIdx: number, w: number, h: number) => void;
}

const SinglePageStage: React.FC<SinglePageStageProps> = ({
  pageIndex,
  url,
  fit,
  rotation,
  zoom,
  viewportWidth,
  viewportHeight,
  knownDim,
  setSingleLoading,
  onMeasured,
}) => {
  const imgRef = useRef<HTMLImageElement | null>(null);
  const [error, setError] = useState(false);
  const [retryCount, setRetryCount] = useState(0);
  const [loaded, setLoaded] = useState(false);

  // Run synchronously right after DOM commit so browser-cached/predecoded images
  // (e.g. from Random-Next or neighbor preloader) reveal immediately instead of
  // racing with a passive useEffect and getting trapped behind the spinner.
  useLayoutEffect(() => {
    const img = imgRef.current;
    if (img && img.complete && img.naturalWidth > 0) {
      onMeasured(pageIndex, img.naturalWidth, img.naturalHeight);
      setError(false);
      setLoaded(true);
      setSingleLoading(false);
      return;
    }
    setError(false);
    setLoaded(false);
    setSingleLoading(true);
  }, [pageIndex, url, retryCount, setSingleLoading, onMeasured]);

  const geom = knownDim
    ? computeSinglePageGeometry({
        naturalWidth: knownDim.w,
        naturalHeight: knownDim.h,
        viewportWidth,
        viewportHeight,
        fit,
        rotation,
        zoom,
      })
    : null;

  return (
    <div
      className="reader-single-frame"
      style={
        geom
          ? {
              width: `${geom.outerWidth}px`,
              height: `${geom.outerHeight}px`,
            }
          : undefined
      }
    >
      {!loaded && !error && <div className="folio-spinner reader-page-spinner" />}
      {!error ? (
        <img
          ref={imgRef}
          key={`${url}#${retryCount}`}
          src={url}
          alt={`第 ${pageIndex + 1} 页`}
          draggable={false}
          className={`reader-single-img ${loaded ? 'is-loaded' : ''}`}
          style={
            geom
              ? {
                  width: `${geom.imgWidth}px`,
                  height: `${geom.imgHeight}px`,
                  transform: rotation ? `rotate(${rotation}deg)` : undefined,
                }
              : {
                  maxWidth: fit === 'contain' || fit === 'width' ? '100vw' : undefined,
                  maxHeight: fit === 'contain' || fit === 'height' ? '100vh' : undefined,
                  transform: rotation ? `rotate(${rotation}deg)` : undefined,
                }
          }
          onLoad={(e) => {
            const img = e.currentTarget;
            if (img.naturalWidth > 0 && img.naturalHeight > 0) {
              onMeasured(pageIndex, img.naturalWidth, img.naturalHeight);
            }
            setLoaded(true);
            setSingleLoading(false);
          }}
          onError={() => {
            setError(true);
            setSingleLoading(false);
          }}
        />
      ) : (
        <div className="spage-error-overlay standalone">
          <span>第 {pageIndex + 1} 页暂时无法读取</span>
          <button
            type="button"
            className="reader-retry"
            onClick={(e) => {
              e.stopPropagation();
              setError(false);
              setLoaded(false);
              setRetryCount((c) => c + 1);
            }}
          >
            <RefreshCw size={14} /> 重新加载
          </button>
        </div>
      )}
    </div>
  );
};

/* ---------- Sub-Stage: Double-Page Monograph Spread ---------- */
interface SpreadLeafProps {
  pageIndex: number;
  url: string;
  slotClass: string;
  fit: ReaderFitMode;
  rotation: ReaderRotation;
  zoom: number;
  maxLeafWidth: number;
  maxLeafHeight: number;
  knownDim?: { w: number; h: number };
  onMeasured: (pgIdx: number, w: number, h: number) => void;
}

const SpreadLeaf: React.FC<SpreadLeafProps> = ({
  pageIndex,
  url,
  slotClass,
  fit,
  rotation,
  zoom,
  maxLeafWidth,
  maxLeafHeight,
  knownDim,
  onMeasured,
}) => {
  const imgRef = useRef<HTMLImageElement | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState(false);
  const [retryCount, setRetryCount] = useState(0);

  useLayoutEffect(() => {
    const img = imgRef.current;
    if (img && img.complete && img.naturalWidth > 0) {
      onMeasured(pageIndex, img.naturalWidth, img.naturalHeight);
      setError(false);
      setLoaded(true);
      return;
    }
    setError(false);
    setLoaded(false);
  }, [pageIndex, url, retryCount, onMeasured]);

  const geom = knownDim
    ? computeSinglePageGeometry({
        naturalWidth: knownDim.w,
        naturalHeight: knownDim.h,
        viewportWidth: maxLeafWidth,
        viewportHeight: maxLeafHeight,
        fit,
        rotation,
        zoom,
      })
    : null;

  return (
    <div
      className={`reader-spread-leaf ${slotClass}`}
      style={
        geom
          ? {
              width: `${geom.outerWidth}px`,
              height: `${geom.outerHeight}px`,
            }
          : undefined
      }
    >
      {!loaded && !error && <div className="folio-spinner reader-page-spinner" />}
      {!error ? (
        <img
          ref={imgRef}
          key={`${url}#${retryCount}`}
          src={url}
          alt={`第 ${pageIndex + 1} 页`}
          draggable={false}
          className={`reader-spread-img ${loaded ? 'is-loaded' : ''}`}
          style={
            geom
              ? {
                  width: `${geom.imgWidth}px`,
                  height: `${geom.imgHeight}px`,
                  transform: rotation ? `rotate(${rotation}deg)` : undefined,
                }
              : {
                  maxWidth: `${maxLeafWidth}px`,
                  maxHeight: `${maxLeafHeight}px`,
                  transform: rotation ? `rotate(${rotation}deg)` : undefined,
                }
          }
          onLoad={(e) => {
            const img = e.currentTarget;
            if (img.naturalWidth > 0 && img.naturalHeight > 0) {
              onMeasured(pageIndex, img.naturalWidth, img.naturalHeight);
            }
            setLoaded(true);
          }}
          onError={() => {
            setError(true);
          }}
        />
      ) : (
        <div className="spage-error-overlay standalone">
          <span>第 {pageIndex + 1} 页加载受阻</span>
          <button
            type="button"
            className="reader-retry"
            onClick={(e) => {
              e.stopPropagation();
              setError(false);
              setLoaded(false);
              setRetryCount((c) => c + 1);
            }}
          >
            <RefreshCw size={14} /> 重新加载
          </button>
        </div>
      )}
    </div>
  );
};

interface SpreadPageStageProps {
  pages: number[];
  pageUrls: string[];
  pageDims: Record<number, { w: number; h: number }>;
  fit: ReaderFitMode;
  rotation: ReaderRotation;
  zoom: number;
  viewportWidth: number;
  viewportHeight: number;
  onMeasured: (pgIdx: number, w: number, h: number) => void;
}

const SpreadPageStage: React.FC<SpreadPageStageProps> = ({
  pages,
  pageUrls,
  pageDims,
  fit,
  rotation,
  zoom,
  viewportWidth,
  viewportHeight,
  onMeasured,
}) => {
  const isPair = pages.length === 2;
  const maxLeafWidth = isPair ? Math.max(120, Math.floor((viewportWidth * 0.98) / 2)) : Math.max(160, Math.floor(viewportWidth * 0.96));
  const maxLeafHeight = Math.max(160, Math.floor(viewportHeight * 0.98));

  return (
    <div className={`reader-spread-stage ${isPair ? 'is-pair' : 'is-solo'}`}>
      {pages.map((pgIdx, slotIdx) => (
        <SpreadLeaf
          key={pgIdx}
          pageIndex={pgIdx}
          url={pageUrls[pgIdx]}
          slotClass={isPair ? (slotIdx === 0 ? 'leaf-left' : 'leaf-right') : 'leaf-solo'}
          fit={fit}
          rotation={rotation}
          zoom={zoom}
          maxLeafWidth={maxLeafWidth}
          maxLeafHeight={maxLeafHeight}
          knownDim={pageDims[pgIdx]}
          onMeasured={onMeasured}
        />
      ))}
      {isPair && <div className="reader-spread-gutter" aria-hidden="true" />}
    </div>
  );
};
