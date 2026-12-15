export function clampScale(scale: number, min = 0.45, max = 2.8): number {
  return Math.min(max, Math.max(min, scale));
}

export function nextScaleFromWheel(currentScale: number, deltaY: number): number {
  const delta = deltaY > 0 ? -0.1 : 0.1;
  return Number(clampScale(currentScale + delta).toFixed(2));
}

/** 2D affine matrix in SVG/DOMMatrix order: x' = a*x + c*y + e, y' = b*x + d*y + f. */
export interface AffineMatrix {
  a: number;
  b: number;
  c: number;
  d: number;
  e: number;
  f: number;
}

export interface Point {
  x: number;
  y: number;
}

/**
 * Map a client (screen) point into the coordinate system whose screen CTM is `ctm`
 * (e.g. `group.getScreenCTM()`), by applying the inverse transform. This accounts
 * for viewBox scaling, preserveAspectRatio letterboxing, pan and zoom in one step.
 */
export function clientToLocal(ctm: AffineMatrix, client: Point): Point | null {
  const det = ctm.a * ctm.d - ctm.b * ctm.c;
  if (!Number.isFinite(det) || Math.abs(det) < 1e-12) {
    return null;
  }
  const dx = client.x - ctm.e;
  const dy = client.y - ctm.f;
  return {
    x: (ctm.d * dx - ctm.c * dy) / det,
    y: (-ctm.b * dx + ctm.a * dy) / det,
  };
}

/**
 * Offset that keeps the scene point under `pivot` (in viewBox units) fixed while the
 * zoom changes from `scale` to `nextScale`, for a `translate(offset) scale(scale)` group.
 */
export function zoomOffsetAt(offset: Point, scale: number, nextScale: number, pivot: Point): Point {
  const sceneX = (pivot.x - offset.x) / scale;
  const sceneY = (pivot.y - offset.y) / scale;
  return { x: pivot.x - sceneX * nextScale, y: pivot.y - sceneY * nextScale };
}

export function clampPoint(point: Point, width: number, height: number): Point {
  return {
    x: Math.min(width, Math.max(0, point.x)),
    y: Math.min(height, Math.max(0, point.y)),
  };
}

/**
 * Limit a drag so the object stays on the board. Bounds widen to include the start
 * position, so an object already partly off the board never jumps when grabbed.
 */
export function clampDragDelta(
  object: { x: number; y: number; width: number; height: number },
  delta: Point,
  board: { width: number; height: number },
): Point {
  const clampAxis = (start: number, size: number, limit: number, d: number) => {
    const min = Math.min(0, start);
    const max = Math.max(limit - size, start);
    return Math.min(max, Math.max(min, start + d)) - start;
  };
  return {
    x: clampAxis(object.x, object.width, board.width, delta.x),
    y: clampAxis(object.y, object.height, board.height, delta.y),
  };
}
