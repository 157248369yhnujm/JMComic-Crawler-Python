import { useSyncExternalStore } from 'react';
import type {
  ReaderCanvasMode,
  ResolvedReaderCanvas,
  ResolvedTheme,
  ThemeMode,
} from '../types/models';

const MODE_KEY = 'jm_theme_mode';
const CANVAS_KEY = 'jmreader2_canvas_mode';
const LEGACY_CANVAS_KEY = 'jmreader2_canvas';

const THEME_MODES: ThemeMode[] = ['auto', 'light', 'dark'];
const CANVAS_MODES: ReaderCanvasMode[] = ['auto', 'ink', 'paper', 'warm', 'oled'];

const META_COLORS: Record<ResolvedTheme | ResolvedReaderCanvas, string> = {
  light: '#f4f0e8',
  dark: '#0b0b0d',
  ink: '#0a0a0b',
  paper: '#f2efe9',
  warm: '#191816',
  oled: '#000000',
};

export interface ThemeSnapshot {
  mode: ThemeMode;
  browserScheme: ResolvedTheme;
  resolvedTheme: ResolvedTheme;
  canvasMode: ReaderCanvasMode;
  resolvedCanvas: ResolvedReaderCanvas;
  readingActive: boolean;
}

function safeReadStorage(key: string): string | null {
  try {
    return typeof localStorage !== 'undefined' ? localStorage.getItem(key) : null;
  } catch {
    return null;
  }
}

function safeWriteStorage(key: string, value: string) {
  try {
    if (typeof localStorage !== 'undefined') {
      localStorage.setItem(key, value);
    }
  } catch {
    // ignore private browsing quota errors
  }
}

function readInitialMode(): ThemeMode {
  const raw = safeReadStorage(MODE_KEY);
  return THEME_MODES.includes(raw as ThemeMode) ? (raw as ThemeMode) : 'auto';
}

function readInitialCanvas(): ReaderCanvasMode {
  const current = safeReadStorage(CANVAS_KEY);
  if (CANVAS_MODES.includes(current as ReaderCanvasMode)) {
    return current as ReaderCanvasMode;
  }
  const legacy = safeReadStorage(LEGACY_CANVAS_KEY);
  if (legacy === 'paper' || legacy === 'warm' || legacy === 'oled') {
    return legacy;
  }
  return 'auto';
}

function detectBrowserScheme(): ResolvedTheme {
  if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
    return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  }
  return 'light';
}

let state: ThemeSnapshot = computeSnapshot(
  readInitialMode(),
  detectBrowserScheme(),
  readInitialCanvas(),
  typeof document !== 'undefined' && document.documentElement.hasAttribute('data-reader-page')
);

const listeners = new Set<() => void>();

function computeSnapshot(
  mode: ThemeMode,
  browserScheme: ResolvedTheme,
  canvasMode: ReaderCanvasMode,
  readingActive: boolean
): ThemeSnapshot {
  const resolvedTheme: ResolvedTheme = mode === 'auto' ? browserScheme : mode;
  const resolvedCanvas: ResolvedReaderCanvas =
    canvasMode === 'auto' ? (resolvedTheme === 'light' ? 'paper' : 'ink') : canvasMode;
  return {
    mode,
    browserScheme,
    resolvedTheme,
    canvasMode,
    resolvedCanvas,
    readingActive,
  };
}

function applyDomTheme(snap: ThemeSnapshot) {
  if (typeof document === 'undefined') return;
  const root = document.documentElement;
  root.dataset.theme = snap.resolvedTheme;
  if (snap.readingActive) {
    root.dataset.readerCanvas = snap.resolvedCanvas;
  } else {
    delete root.dataset.readerCanvas;
  }
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) {
    const colorKey = snap.readingActive ? snap.resolvedCanvas : snap.resolvedTheme;
    meta.setAttribute('content', META_COLORS[colorKey]);
  }
}

function updateState(next: ThemeSnapshot) {
  const changed =
    next.mode !== state.mode ||
    next.browserScheme !== state.browserScheme ||
    next.resolvedTheme !== state.resolvedTheme ||
    next.canvasMode !== state.canvasMode ||
    next.resolvedCanvas !== state.resolvedCanvas ||
    next.readingActive !== state.readingActive;

  state = next;
  applyDomTheme(state);
  if (changed) {
    for (const fn of listeners) fn();
  }
}

if (typeof window !== 'undefined') {
  applyDomTheme(state);
  if (typeof window.matchMedia === 'function') {
    const media = window.matchMedia('(prefers-color-scheme: dark)');
    media.addEventListener('change', () => {
      updateState(
        computeSnapshot(state.mode, detectBrowserScheme(), state.canvasMode, state.readingActive)
      );
    });
  }
  window.addEventListener('storage', (e) => {
    if (e.key !== null && e.key !== MODE_KEY && e.key !== CANVAS_KEY) return;
    updateState(
      computeSnapshot(
        readInitialMode(),
        detectBrowserScheme(),
        readInitialCanvas(),
        state.readingActive
      )
    );
  });
}

export function setThemeMode(mode: ThemeMode) {
  if (!THEME_MODES.includes(mode)) return;
  safeWriteStorage(MODE_KEY, mode);
  updateState(computeSnapshot(mode, detectBrowserScheme(), state.canvasMode, state.readingActive));
}

export function setReaderCanvasMode(canvasMode: ReaderCanvasMode) {
  if (!CANVAS_MODES.includes(canvasMode)) return;
  safeWriteStorage(CANVAS_KEY, canvasMode);
  updateState(computeSnapshot(state.mode, detectBrowserScheme(), canvasMode, state.readingActive));
}

export function setReaderThemeActive(active: boolean) {
  updateState(
    computeSnapshot(state.mode, detectBrowserScheme(), state.canvasMode, Boolean(active))
  );
}

export function getThemeSnapshot(): ThemeSnapshot {
  return state;
}

export function subscribeTheme(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useTheme(): ThemeSnapshot {
  return useSyncExternalStore(subscribeTheme, getThemeSnapshot, getThemeSnapshot);
}
