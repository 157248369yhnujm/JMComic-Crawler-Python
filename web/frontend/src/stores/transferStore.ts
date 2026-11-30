import { useSyncExternalStore } from 'react';
import { api } from '../api/client';
import type { DownloadStatus, DownloadTask } from '../types/models';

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

const statusOrder: Record<DownloadStatus, number> = {
  pending: 0, queued: 1, running: 2, cancelled: 3, failed: 3, completed: 3,
};

function newestTask(existing: DownloadTask, incoming: DownloadTask): DownloadTask {
  return statusOrder[existing.status] > statusOrder[incoming.status] ? existing : incoming;
}

function applySnapshot(tasks: DownloadTask[]) {
  appliedRequestSeq = ++listRequestSeq;
  const existing = new Map(state.tasks.map((task) => [task.task_id, task]));
  updateTasks(tasks.map((task) => {
    const previous = existing.get(task.task_id);
    return previous ? newestTask(previous, task) : task;
  }));
}

function updateTasks(tasks: DownloadTask[]) {
  const nextTasks = [...tasks].sort((a, b) => (b.created_at ?? 0) - (a.created_at ?? 0));
  const present = new Set(nextTasks.map((task) => task.task_id));
  for (const id of prevStatusById.keys()) {
    if (!present.has(id)) prevStatusById.delete(id);
  }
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

  const activeCount = countActiveTasks(nextTasks);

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

    es.addEventListener('snapshot', (event: MessageEvent<string>) => {
      if (eventSource !== es) return;
      try {
        const payload = JSON.parse(event.data) as { tasks?: DownloadTask[] };
        if (Array.isArray(payload.tasks)) applySnapshot(payload.tasks);
      } catch {
        // Ignore malformed frames.
      }
    });

    function applyTaskEvent(event: MessageEvent<string>) {
      if (eventSource !== es) return;
      try {
        const { task_id, status, jm_id, kind, progress, save_path, error, created_at, extras } =
          JSON.parse(event.data) as Partial<DownloadTask> & { kind?: DownloadTask['type'] };
        if (!task_id || !status) return;
        appliedRequestSeq = ++listRequestSeq;
        const existing = state.tasks.find((task) => task.task_id === task_id);
        const incoming: DownloadTask = {
          ...existing,
          task_id,
          type: kind ?? existing?.type ?? 'album',
          jm_id: jm_id ?? existing?.jm_id ?? '',
          status,
          progress: { ...existing?.progress, ...progress },
          save_path: save_path ?? existing?.save_path,
          error: error ?? existing?.error,
          created_at: created_at ?? existing?.created_at,
          extras: extras ?? existing?.extras,
        };
        const next = existing
          ? state.tasks.map((task) => task.task_id === task_id ? newestTask(task, incoming) : task)
          : [incoming, ...state.tasks];
        updateTasks(next);
      } catch {
        // Ignore malformed frames.
      }
    }

    es.addEventListener('progress', applyTaskEvent);
    es.addEventListener('status', applyTaskEvent);

    es.onerror = () => {
      if (eventSource === es) closeSseStream();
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
    applySnapshot(Array.isArray(res?.tasks) ? res.tasks : []);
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
