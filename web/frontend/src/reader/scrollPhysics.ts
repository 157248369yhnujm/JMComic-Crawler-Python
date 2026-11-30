export interface ScrollMotionAdapter {
  now: () => number;
  requestFrame: (cb: (ts: number) => void) => number;
  cancelFrame: (id: number) => void;
  getPosition: () => number;
  setPosition: (pos: number) => void;
  getViewportSize: () => number;
  getMaxPosition: () => number;
  prefersReducedMotion?: () => boolean;
}

export interface ScrollMotionController {
  press: (directionSign: 1 | -1) => void;
  release: () => void;
  shift: (delta: number) => void;
  stop: () => void;
  isAnimating: () => boolean;
}

const TAP_RATIO = 0.2;
const MAX_PENDING_RATIO = 0.6;
const TAP_DURATION_MS = 220;
const HOLD_THRESHOLD_MS = 180;
const COAST_DURATION_MS = 150;

function easeOutCubic(t: number): number {
  const clamped = Math.max(0, Math.min(1, t));
  return 1 - Math.pow(1 - clamped, 3);
}

export function createScrollMotion(adapter: ScrollMotionAdapter): ScrollMotionController {
  let rafId: number | null = null;
  let mode: 'idle' | 'tap' | 'hold' | 'coast' = 'idle';
  let activeSign: 1 | -1 = 1;

  let startTime = 0;
  let startPos = 0;
  let targetPos = 0;
  let holdTimer: ReturnType<typeof setTimeout> | null = null;
  let lastFrameTs = 0;
  let velocityPxPerSec = 0;

  function clampPos(pos: number): number {
    return Math.max(0, Math.min(adapter.getMaxPosition(), pos));
  }

  function clearHoldTimer() {
    if (holdTimer !== null) {
      clearTimeout(holdTimer);
      holdTimer = null;
    }
  }

  function cancelLoop() {
    if (rafId !== null) {
      adapter.cancelFrame(rafId);
      rafId = null;
    }
  }

  function step(frameTs: number) {
    rafId = null;
    const now = typeof frameTs === 'number' ? frameTs : adapter.now();
    const vp = Math.max(100, adapter.getViewportSize());

    if (mode === 'tap') {
      const elapsed = Math.max(0, now - startTime);
      const progress = Math.min(1, elapsed / TAP_DURATION_MS);
      const eased = easeOutCubic(progress);
      const next = clampPos(startPos + (targetPos - startPos) * eased);
      const prev = adapter.getPosition();
      const dt = Math.max(1, now - (lastFrameTs || startTime));
      velocityPxPerSec = ((next - prev) / dt) * 1000;
      lastFrameTs = now;
      adapter.setPosition(next);

      if (progress < 1 && Math.abs(targetPos - next) > 0.5) {
        rafId = adapter.requestFrame(step);
      } else {
        mode = 'idle';
        velocityPxPerSec = 0;
      }
      return;
    }

    if (mode === 'hold') {
      const dtSec = Math.min(0.064, Math.max(0.001, (now - lastFrameTs) / 1000));
      lastFrameTs = now;
      const steadySpeed = vp * activeSign; // 1.0 viewport per second
      // Smoothly blend inherited tap velocity toward steady 1 vp/s
      velocityPxPerSec = velocityPxPerSec + (steadySpeed - velocityPxPerSec) * Math.min(1, dtSec * 12);
      const current = adapter.getPosition();
      const next = clampPos(current + velocityPxPerSec * dtSec);
      adapter.setPosition(next);

      if ((activeSign > 0 && next < adapter.getMaxPosition()) || (activeSign < 0 && next > 0)) {
        rafId = adapter.requestFrame(step);
      } else {
        mode = 'idle';
        velocityPxPerSec = 0;
      }
      return;
    }

    if (mode === 'coast') {
      const elapsed = Math.max(0, now - startTime);
      const progress = Math.min(1, elapsed / COAST_DURATION_MS);
      const eased = easeOutCubic(progress);
      const next = clampPos(startPos + (targetPos - startPos) * eased);
      adapter.setPosition(next);

      if (progress < 1 && Math.abs(targetPos - next) > 0.5) {
        rafId = adapter.requestFrame(step);
      } else {
        mode = 'idle';
        velocityPxPerSec = 0;
      }
    }
  }

  function ensureRunning() {
    if (rafId === null && mode !== 'idle') {
      rafId = adapter.requestFrame(step);
    }
  }

  return {
    press(directionSign: 1 | -1) {
      const vp = Math.max(100, adapter.getViewportSize());
      const stepDelta = vp * TAP_RATIO * directionSign;

      if (adapter.prefersReducedMotion?.()) {
        adapter.setPosition(clampPos(adapter.getPosition() + stepDelta));
        return;
      }

      clearHoldTimer();
      const sameDirection = mode === 'tap' && activeSign === directionSign;
      if (activeSign !== directionSign) velocityPxPerSec = 0;
      activeSign = directionSign;
      const now = adapter.now();
      const current = adapter.getPosition();
      const maxPending = vp * MAX_PENDING_RATIO;

      const baseTarget = sameDirection ? targetPos : current;
      const rawRemaining = baseTarget - current + stepDelta;
      const clampedRemaining =
        directionSign > 0
          ? Math.min(maxPending, Math.max(0, rawRemaining))
          : Math.max(-maxPending, Math.min(0, rawRemaining));

      startPos = current;
      targetPos = clampPos(current + clampedRemaining);
      startTime = now;
      lastFrameTs = now;
      mode = 'tap';
      ensureRunning();

      holdTimer = setTimeout(() => {
        holdTimer = null;
        if (mode === 'tap') {
          mode = 'hold';
          lastFrameTs = adapter.now();
          if (Math.abs(velocityPxPerSec) < vp * 0.35) {
            velocityPxPerSec = vp * 0.65 * activeSign;
          }
          ensureRunning();
        }
      }, HOLD_THRESHOLD_MS);
    },

    release() {
      clearHoldTimer();
      if (mode === 'hold') {
        const now = adapter.now();
        const current = adapter.getPosition();
        const coastDist = velocityPxPerSec * 0.08;
        startPos = current;
        targetPos = clampPos(current + coastDist);
        startTime = now;
        mode = 'coast';
        ensureRunning();
      }
    },

    shift(delta: number) {
      if (!delta || !Number.isFinite(delta)) return;
      startPos += delta;
      targetPos += delta;
    },

    stop() {
      clearHoldTimer();
      cancelLoop();
      mode = 'idle';
      velocityPxPerSec = 0;
    },

    isAnimating() {
      return mode !== 'idle';
    },
  };
}
