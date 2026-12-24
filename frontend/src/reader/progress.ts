export interface ProgressPayload {
  current_page: number;
  total_pages: number;
}

export type ProgressSender = (payload: ProgressPayload) => Promise<unknown>;

export interface ProgressWriterOptions {
  send: ProgressSender;
  debounceMs?: number;
  retryDelayMs?: number;
  retries?: number;
}

interface PendingJob extends ProgressPayload {
  attempts: number;
}

export class ProgressWriter {
  private readonly send: ProgressSender;
  private readonly debounceMs: number;
  private readonly retryDelayMs: number;
  private readonly maxRetries: number;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private retryTimer: ReturnType<typeof setTimeout> | null = null;
  private pending: PendingJob | null = null;
  private inflight = false;
  private flushRequested = false;
  private closing = false;
  private disposed = false;

  constructor(options: ProgressWriterOptions) {
    this.send = options.send;
    this.debounceMs = options.debounceMs ?? 500;
    this.retryDelayMs = options.retryDelayMs ?? 1_000;
    this.maxRetries = options.retries ?? 3;
  }

  queue(page: number, total: number, options: { immediate?: boolean } = {}): void {
    if (this.disposed || this.closing) return;
    if (!Number.isFinite(page) || !Number.isFinite(total) || total <= 0) return;
    const safePage = Math.max(0, Math.min(Math.floor(page), Math.floor(total) - 1));
    this.pending = {
      current_page: safePage,
      total_pages: Math.floor(total),
      attempts: this.pending?.attempts ?? 0,
    };
    if (this.timer !== null) {
      clearTimeout(this.timer);
      this.timer = null;
    }
    if (options.immediate) {
      this.flush();
      return;
    }
    this.timer = setTimeout(() => {
      this.timer = null;
      this.flush();
    }, this.debounceMs);
  }

  flushNow(options: { force?: boolean } = {}): void {
    if (this.disposed) return;
    if (this.timer !== null) {
      clearTimeout(this.timer);
      this.timer = null;
    }
    if (this.retryTimer !== null) {
      clearTimeout(this.retryTimer);
      this.retryTimer = null;
    }
    if (this.inflight) {
      if (this.pending) {
        if (options.force) {
          const job = this.pending;
          this.pending = null;
          this.flushRequested = false;
          this.invoke(job).catch(() => undefined);
          return;
        }
        this.flushRequested = true;
      }
      return;
    }
    this.flush();
  }

  flushAndDispose(): void {
    if (this.disposed) return;
    this.closing = true;
    if (this.timer !== null) {
      clearTimeout(this.timer);
      this.timer = null;
    }
    if (this.retryTimer !== null) {
      clearTimeout(this.retryTimer);
      this.retryTimer = null;
    }
    if (!this.pending) {
      this.disposed = true;
      return;
    }
    if (this.inflight) {
      this.flushRequested = true;
      return;
    }
    this.sendFinal();
  }

  private invoke(job: PendingJob): Promise<unknown> {
    try {
      return Promise.resolve(
        this.send({ current_page: job.current_page, total_pages: job.total_pages }),
      );
    } catch (error) {
      return Promise.reject(error);
    }
  }

  private sendFinal(): void {
    const job = this.pending;
    this.pending = null;
    this.flushRequested = false;
    this.disposed = true;
    if (!job) return;
    this.inflight = true;
    this.invoke(job)
      .catch(() => undefined)
      .finally(() => {
        this.inflight = false;
      });
  }

  private flush(): void {
    if (this.disposed || this.inflight || !this.pending) return;
    const job = this.pending;
    this.pending = null;
    this.flushRequested = false;
    this.inflight = true;
    this.invoke(job)
      .then(() => {
        this.inflight = false;
        if (this.disposed) return;
        if (this.closing) {
          this.sendFinal();
          return;
        }
        if (this.pending) this.flush();
      })
      .catch(() => {
        this.inflight = false;
        if (this.disposed) return;
        if (this.closing) {
          this.sendFinal();
          return;
        }
        if (this.flushRequested && this.pending) {
          this.flush();
          return;
        }
        const next: PendingJob = this.pending ?? { ...job, attempts: job.attempts };
        next.attempts += 1;
        this.pending = next;
        if (next.attempts > this.maxRetries) return;
        this.retryTimer = setTimeout(() => {
          this.retryTimer = null;
          this.flush();
        }, this.retryDelayMs);
      });
  }

  dispose(): void {
    this.disposed = true;
    this.closing = true;
    this.flushRequested = false;
    if (this.timer !== null) clearTimeout(this.timer);
    if (this.retryTimer !== null) clearTimeout(this.retryTimer);
    this.timer = null;
    this.retryTimer = null;
    this.pending = null;
  }
}
