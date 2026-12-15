import { describe, expect, it } from "vitest";

import {
  clampDragDelta,
  clampScale,
  clientToLocal,
  nextScaleFromWheel,
  zoomOffsetAt,
} from "../../apps/web/src/components/canvasMath";

describe("canvas zoom math", () => {
  it("clamps scale between min and max", () => {
    expect(clampScale(0.1)).toBe(0.45);
    expect(clampScale(5)).toBe(2.8);
    expect(clampScale(1.4)).toBe(1.4);
  });

  it("updates scale from mouse wheel delta", () => {
    expect(nextScaleFromWheel(1, -20)).toBe(1.1);
    expect(nextScaleFromWheel(1, 20)).toBe(0.9);
  });
});

describe("pointer mapping", () => {
  it("inverts a letterboxed viewBox + pan + zoom transform", () => {
    // 900x600 viewBox in a 1200x440 element: uniform scale 440/600, centered with
    // (1200 - 900 * 440/600) / 2 = 270px bars; then translate(30, 30) scale(2).
    const s = 440 / 600;
    const ctm = { a: 2 * s, b: 0, c: 0, d: 2 * s, e: 270 + 30 * s, f: 30 * s };

    const local = clientToLocal(ctm, { x: 270 + (30 + 2 * 100) * s, y: (30 + 2 * 50) * s });

    expect(local?.x).toBeCloseTo(100);
    expect(local?.y).toBeCloseTo(50);
  });

  it("returns null for a degenerate transform", () => {
    expect(clientToLocal({ a: 0, b: 0, c: 0, d: 0, e: 0, f: 0 }, { x: 1, y: 1 })).toBeNull();
  });

  it("zooming about a pivot keeps the scene point under it fixed", () => {
    const offset = { x: 30, y: 30 };
    const pivot = { x: 400, y: 250 };
    const next = zoomOffsetAt(offset, 1, 2, pivot);

    // Scene point under the pivot before: (370, 220). After: same point, same place.
    expect(next.x + 370 * 2).toBeCloseTo(pivot.x);
    expect(next.y + 220 * 2).toBeCloseTo(pivot.y);
  });

  it("clamps drags to the board without jumping objects already off it", () => {
    const board = { width: 820, height: 520 };
    const inside = { x: 700, y: 10, width: 100, height: 50 };
    const overhanging = { x: 780, y: 10, width: 100, height: 50 };

    expect(clampDragDelta(inside, { x: 500, y: -100 }, board)).toEqual({ x: 20, y: -10 });
    expect(clampDragDelta(overhanging, { x: 0, y: 0 }, board)).toEqual({ x: 0, y: 0 });
    expect(clampDragDelta(overhanging, { x: -30, y: 0 }, board)).toEqual({ x: -30, y: 0 });
  });
});
