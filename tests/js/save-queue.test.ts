import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { createSaveQueue, type SaveStatus } from "../../apps/web/src/state/saveQueue";

/** A save function whose calls resolve/reject only when the test says so. */
function controlledSave() {
  const calls: Array<{ value: string; resolve: () => void; reject: (e: Error) => void }> = [];
  let active = 0;
  let maxActive = 0;
  const save = (value: string) =>
    new Promise<void>((resolve, reject) => {
      active += 1;
      maxActive = Math.max(maxActive, active);
      const done = () => {
        active -= 1;
      };
      calls.push({
        value,
        resolve: () => {
          done();
          resolve();
        },
        reject: (e) => {
          done();
          reject(e);
        },
      });
    });
  return { save, calls, maxActive: () => maxActive };
}

const tick = () => new Promise((r) => setTimeout(r, 0));

describe("save queue", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("debounces and only writes the latest value", async () => {
    const save = vi.fn(async () => undefined);
    const queue = createSaveQueue<string>({ save, debounceMs: 900 });

    queue.schedule("a");
    queue.schedule("b");
    queue.schedule("c");
    expect(save).not.toHaveBeenCalled();

    await vi.advanceTimersByTimeAsync(900);

    expect(save).toHaveBeenCalledTimes(1);
    expect(save).toHaveBeenCalledWith("c");
    expect(queue.hasUnsaved()).toBe(false);
  });

  it("never overlaps saves, so an older save cannot land after a newer one", async () => {
    const ctl = controlledSave();
    const queue = createSaveQueue<string>({ save: ctl.save, debounceMs: 10 });

    queue.schedule("old");
    await vi.advanceTimersByTimeAsync(10);
    expect(ctl.calls.map((c) => c.value)).toEqual(["old"]);

    queue.schedule("new");
    await vi.advanceTimersByTimeAsync(10);
    // "new" waits for "old" instead of racing it.
    expect(ctl.calls).toHaveLength(1);

    ctl.calls[0]?.resolve();
    await vi.advanceTimersByTimeAsync(0);
    expect(ctl.calls.map((c) => c.value)).toEqual(["old", "new"]);
    ctl.calls[1]?.resolve();
    await vi.advanceTimersByTimeAsync(0);

    expect(ctl.maxActive()).toBe(1);
    expect(queue.hasUnsaved()).toBe(false);
  });

  it("flush resolves only after everything scheduled so far is saved", async () => {
    const ctl = controlledSave();
    const queue = createSaveQueue<string>({ save: ctl.save, debounceMs: 900 });
    let flushed = false;

    queue.schedule("spec");
    const flushing = queue.flush().then(() => {
      flushed = true;
    });
    await vi.advanceTimersByTimeAsync(0);

    expect(ctl.calls.map((c) => c.value)).toEqual(["spec"]); // no debounce wait
    expect(flushed).toBe(false);
    ctl.calls[0]?.resolve();
    await flushing;
    expect(flushed).toBe(true);
  });

  it("keeps a failed value and retries it on the next flush", async () => {
    const statuses: SaveStatus["kind"][] = [];
    const save = vi
      .fn<(value: string) => Promise<void>>()
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue(undefined);
    const queue = createSaveQueue<string>({
      save,
      onStatus: (s) => statuses.push(s.kind),
    });

    queue.schedule("spec");
    await expect(queue.flush()).rejects.toThrow("offline");
    expect(queue.hasUnsaved()).toBe(true);

    await queue.flush();

    expect(save).toHaveBeenNthCalledWith(2, "spec");
    expect(queue.hasUnsaved()).toBe(false);
    expect(statuses).toContain("error");
    expect(statuses.at(-1)).toBe("saved");
  });

  it("hands pending changes to the unload saver, or reports that it could not", async () => {
    const onUnload = vi.fn((value: string) => value !== "too-big");
    const queue = createSaveQueue<string>({ save: async () => undefined, saveOnUnload: onUnload });

    expect(queue.flushOnUnload()).toBe(true); // nothing pending

    queue.schedule("small");
    expect(queue.flushOnUnload()).toBe(true);
    expect(onUnload).toHaveBeenLastCalledWith("small");

    queue.schedule("too-big");
    expect(queue.flushOnUnload()).toBe(false); // browser should confirm leaving
    await tick;
  });
});
