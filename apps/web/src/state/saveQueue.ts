/**
 * Serialized, debounced persistence for the editor's working spec.
 *
 * Guarantees:
 * - At most one save is in flight; saves never overlap, so an older request can
 *   never land after (and overwrite) a newer one.
 * - Only the latest scheduled value is written; intermediate values are skipped.
 * - `flush()` resolves once everything scheduled before the call is persisted, so
 *   callers (job submission, explicit saves) see the server match the editor.
 * - `flushOnUnload()` sends the pending value with a request that survives page
 *   unload (fetch keepalive), for tab close / navigation.
 */

export type SaveStatus =
  | { kind: "idle" }
  | { kind: "pending" }
  | { kind: "saving" }
  | { kind: "saved"; at: Date }
  | { kind: "error"; message: string };

export interface SaveQueueOptions<T> {
  save: (value: T) => Promise<unknown>;
  /** Fire-and-forget save that survives unload. Return false if it could not be sent. */
  saveOnUnload?: (value: T) => boolean;
  debounceMs?: number;
  onStatus?: (status: SaveStatus) => void;
}

export interface SaveQueue<T> {
  schedule(value: T): void;
  flush(): Promise<void>;
  /** True when a value has been scheduled but not yet successfully saved. */
  hasUnsaved(): boolean;
  /** Returns false if unsaved changes could not be handed off (caller should warn). */
  flushOnUnload(): boolean;
  dispose(): void;
}

export function createSaveQueue<T>({
  save,
  saveOnUnload,
  debounceMs = 900,
  onStatus,
}: SaveQueueOptions<T>): SaveQueue<T> {
  let pending: { value: T } | null = null;
  let inFlight: Promise<void> | null = null;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let lastError = false;

  const clearTimer = () => {
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
  };

  const drain = (): Promise<void> => {
    if (inFlight) {
      return inFlight;
    }
    inFlight = (async () => {
      try {
        while (pending) {
          const { value } = pending;
          pending = null;
          onStatus?.({ kind: "saving" });
          try {
            await save(value);
            lastError = false;
          } catch (error) {
            // Keep the value unless something newer was scheduled meanwhile.
            pending ??= { value };
            lastError = true;
            onStatus?.({
              kind: "error",
              message: error instanceof Error ? error.message : "Save failed",
            });
            throw error;
          }
        }
        onStatus?.({ kind: "saved", at: new Date() });
      } finally {
        inFlight = null;
      }
    })();
    return inFlight;
  };

  return {
    schedule(value) {
      pending = { value };
      onStatus?.({ kind: "pending" });
      clearTimer();
      timer = setTimeout(() => {
        timer = null;
        drain().catch(() => {
          // Reported via onStatus; the value stays pending for the next attempt.
        });
      }, debounceMs);
    },

    async flush() {
      clearTimer();
      // Wait for an in-flight save, then save whatever is pending after it.
      if (inFlight) {
        await inFlight.catch(() => undefined);
      }
      if (pending) {
        await drain();
      }
    },

    hasUnsaved() {
      return pending !== null || inFlight !== null || lastError;
    },

    flushOnUnload() {
      clearTimer();
      if (!pending) {
        return inFlight === null;
      }
      const sent = saveOnUnload ? saveOnUnload(pending.value) : false;
      if (sent) {
        pending = null;
      }
      return sent && inFlight === null;
    },

    dispose() {
      clearTimer();
    },
  };
}
