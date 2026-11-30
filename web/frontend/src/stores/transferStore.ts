import { useSyncExternalStore } from 'react';
import { api } from '../api/client';
import type { DownloadProgress, DownloadStatus, DownloadTask } from '../types/models';

export interface TransferSnapshot {
  tasks: DownloadTask[];
  activeCount: number;
  streaming: boolean;
  aggregateSpeed: string;
  drawerOpen: boolean;
}

const ACTIVE_STATUSES = new Set<DownloadStatus>(['pending', 'queued', 'running']);

export function isTaskActive(status?: string): boolean {
  return ACTIVE_STATUSES.has(status as DownloadStatus);
}

export function countActiveTasks(tasks: DownloadTask[]): number {
  let count = 0;
  for (const t of tasks) {
    if (isTaskActive(t.status)) count += 1;
  }
  return count;
}

let state: TransferSnapshot = {
  tasks: [],
  activeCount: 0,
  streaming: false,
  aggregateSpeed: '',
  drawerOpen: false,
};

let listRequestSeq = 0;
let appliedRequestSeq = 0;
const prevStatusById = new Map<string, DownloadStatus>();
const completionListeners = new Set<(task: DownloadTask) => void>();
const listeners = new Set<() => void>();

let eventSource: EventSource | null = null;
let idleCloseTimer: ReturnType<typeof setTimeout> | null = null;
let backgroundPollTimer: ReturnType<typeof setInterval> | null = null;

function computeAggregateSpeed(tasks: DownloadTask[]): string {
  for (const t of tasks) {
    if (t.status === 'running' && t.progress?.download_speed) {
      return t.progress.download_speed;
    }
  }
  return '';
}

function emit() {
  for (const fn of listeners) fn();
}

function updateTasks(nextTasks: DownloadTask[], explicitActiveCount?: number) {
  const completedNow: DownloadTask[] = [];

  for (const task of nextTasks) {
    const prev = prevStatusById.get(task.task_id);
    if (prev !== task.status) {
      prevStatusById.set(task.task_id, task.status);
      if (prev && isTaskActive(prev) && task.status === 'completed') {
        completedNow.push(task);
      }
    }
  }

  const activeCount =
    typeof explicitActiveCount === 'number' ? explicitActiveCount : countActiveTasks(nextTasks);

  state = {
    ...state,
    tasks: nextTasks,
    activeCount,
    aggregateSpeed: computeAggregateSpeed(nextTasks),
  };
  emit();

  for (const doneTask of completedNow) {
    for (const cb of completionListeners) cb(doneTask);
  }

  manageStreamLifecycle(activeCount);
}

function manageStreamLifecycle(activeCount: number) {
  if (typeof window === 'undefined' || typeof EventSource === 'undefined') return;

  if (activeCount > 0) {
    if (idleCloseTimer) {
      clearTimeout(idleCloseTimer);
      idleCloseTimer = null;
    }
    openSseStream();
  } else if (eventSource) {
    if (!idleCloseTimer) {
      idleCloseTimer = setTimeout(() => {
        idleCloseTimer = null;
        if (state.activeCount === 0) {
          closeSseStream();
        }
      }, 1200);
    }
  }
}

function openSseStream() {
  if (eventSource || typeof EventSource === 'undefined') return;
  try {
    const es = new EventSource('/api/stream/downloads');
    eventSource = es;
    state = { ...state, streaming: true };
    emit();

    es.addEventListener('snapshot', (ev: MessageEvent) => {
      try {
        const payload = JSON.parse(ev.data) as { tasks?: DownloadTask[] };
        if (Array.isArray(payload.tasks) && payload.tasks.length > 0) {
          const map = new Map<string, DownloadTask>();
          for (const existing of state.tasks) map.set(existing.task_id, existing);
          for (const incoming of payload.tasks) {
            const prev = map.get(incoming.task_id);
            map.set(incoming.task_id, prev ? { ...prev, ...incoming } : incoming);
          }
          updateTasks(Array.from(map.values()));
        }
      } catch {
        // ignore malformed frame
      }
    });

    es.addEventListener('progress', (ev: MessageEvent) => {
      try {
        const payload = JSON.parse(ev.data) as {
          task_id: string;
          status: DownloadStatus;
          jm_id: string;
          kind: 'album' | 'photo';
          progress: Partial<DownloadProgress>;
        };
        if (!payload.task_id) return;
        let found = false;
        const next = state.tasks.map((t) => {
          if (t.task_id !== payload.task_id) return t;
          found = true;
          return {
            ...t,
            status: payload.status || t.status,
            progress: { ...(t.progress || {}), ...(payload.progress || {}) },
          };
        });
        if (!found) {
          next.unshift({
            task_id: payload.task_id,
            type: payload.kind || 'album',
            jm_id: payload.jm_id || '',
            status: payload.status || 'running',
            progress: payload.progress || {},
          });
        }
        updateTasks(next);
      } catch {
        // ignore
      }
    });

    es.addEventListener('status', (ev: MessageEvent) => {
      try {
        const payload = JSON.parse(ev.data) as {
          task_id: string;
          status: DownloadStatus;
          jm_id: string;
          kind: 'album' | 'photo';
          save_path?: string;
          error?: string;
        };
        if (!payload.task_id) return;
        let found = false;
        const next = state.tasks.map((t) => {
          if (t.task_id !== payload.task_id) return t;
          found = true;
          return {
            ...t,
            status: payload.status,
            save_path: payload.save_path ?? t.save_path,
            error: payload.error ?? t.error,
          };
        });
        if (!found) {
          next.unshift({
            task_id: payload.task_id,
            type: payload.kind || 'album',
            jm_id: payload.jm_id || '',
            status: payload.status,
            save_path: payload.save_path,
            error: payload.error,
          });
        }
        updateTasks(next);
      } catch {
        // ignore
      }
    });

    es.onerror = () => {
      closeSseStream();
    };
  } catch {
    closeSseStream();
  }
}

export function closeSseStream() {
  if (idleCloseTimer) {
    clearTimeout(idleCloseTimer);
    idleCloseTimer = null;
  }
  if (eventSource) {
    try {
      eventSource.close();
    } catch {
      // ignore
    }
    eventSource = null;
    state = { ...state, streaming: false };
    emit();
  }
}

/**
 * Monotonically guarded snapshot fetch. Older out-of-order responses are discarded
 * so a delayed poll can never overwrite a fresher snapshot.
 */
export async function refreshDownloads(): Promise<TransferSnapshot> {
  const seq = ++listRequestSeq;
  try {
    const res = await api.listDownloads();
    if (seq < appliedRequestSeq) {
      return state;
    }
    appliedRequestSeq = seq;
    const tasks = Array.isArray(res?.tasks) ? res.tasks : [];
    const activeCount =
      typeof res?.active_count === 'number' ? res.active_count : countActiveTasks(tasks);
    updateTasks(tasks, activeCount);
  } catch {
    // silently retain current snapshot on transient error
  }
  return state;
}

export function startTransferMonitor() {
  if (typeof window === 'undefined') return;
  void refreshDownloads();

  if (!backgroundPollTimer) {
    backgroundPollTimer = setInterval(() => {
      if (document.visibilityState === 'hidden') return;
      if (!eventSource) {
        void refreshDownloads();
      }
    }, 8000);
  }

  window.addEventListener('pagehide', closeSseStream);
}

export function setTransferDrawerOpen(open: boolean) {
  if (state.drawerOpen === open) return;
  state = { ...state, drawerOpen: open };
  emit();
  if (open) {
    void refreshDownloads();
  }
}

export function onTaskCompleted(cb: (task: DownloadTask) => void): () => void {
  completionListeners.add(cb);
  return () => completionListeners.delete(cb);
}

export function subscribeTransfers(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function getTransfersSnapshot(): TransferSnapshot {
  return state;
}

export function useTransfers(): TransferSnapshot {
  return useSyncExternalStore(subscribeTransfers, getTransfersSnapshot, getTransfersSnapshot);
}
