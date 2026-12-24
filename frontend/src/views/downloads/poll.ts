export interface VisibilitySource {
  readonly visibilityState?: DocumentVisibilityState;
  readonly hidden?: boolean;
  addEventListener(type: "visibilitychange", listener: () => void): void;
  removeEventListener(type: "visibilitychange", listener: () => void): void;
}

export function isPageHidden(source: VisibilitySource): boolean {
  return source.hidden === true || source.visibilityState === "hidden";
}

export interface VisiblePoller {
  stop: () => void;
  tick: () => void;
}

export function startVisiblePolling(
  callback: () => void,
  intervalMs: number,
  source: VisibilitySource = document,
): VisiblePoller {
  let disposed = false;

  const tick = (): void => {
    if (disposed) return;
    if (!isPageHidden(source)) callback();
  };

  tick();
  const timer = setInterval(tick, intervalMs);

  const onVisibilityChange = (): void => {
    if (!isPageHidden(source)) tick();
  };
  source.addEventListener("visibilitychange", onVisibilityChange);

  return {
    tick,
    stop: () => {
      if (disposed) return;
      disposed = true;
      clearInterval(timer);
      source.removeEventListener("visibilitychange", onVisibilityChange);
    },
  };
}
