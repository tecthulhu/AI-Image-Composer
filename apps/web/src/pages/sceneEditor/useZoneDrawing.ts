import { useCallback, useEffect, useState } from "react";
import type { SceneSpec } from "@ai-image-composer/shared";

import type { ZoneDrawingMode } from "../../components/ZoneEditor";
import { addZoneLassoCommand, addZoneRectCommand, type SceneCommand } from "../../state/commands";

type Point = { x: number; y: number };

/** Rect/lasso zone drawing state shared by the canvas and the zone editor. */
export function useZoneDrawing(sceneSpec: SceneSpec, executeCommand: (c: SceneCommand) => void) {
  const [zoneDrawingMode, setZoneDrawingMode] = useState<ZoneDrawingMode>("NONE");
  const [pendingZoneName, setPendingZoneName] = useState("Zone 1");
  const [pendingLassoPoints, setPendingLassoPoints] = useState<Point[]>([]);

  useEffect(() => {
    setPendingZoneName(`Zone ${sceneSpec.zones.length + 1}`);
  }, [sceneSpec.zones.length]);

  const zoneName = pendingZoneName || `Zone ${sceneSpec.zones.length + 1}`;

  const beginRectZoneDrawing = () => {
    setPendingLassoPoints([]);
    setZoneDrawingMode("RECT");
  };

  const beginLassoZoneDrawing = () => {
    setPendingLassoPoints([]);
    setZoneDrawingMode("LASSO");
  };

  const cancelZoneDrawing = useCallback(() => {
    setZoneDrawingMode("NONE");
    setPendingLassoPoints([]);
  }, []);

  const createRectZone = (zone: { x: number; y: number; width: number; height: number }) => {
    executeCommand(addZoneRectCommand(zoneName, zone.x, zone.y, zone.width, zone.height));
    setZoneDrawingMode("NONE");
  };

  const appendLassoPoint = (point: Point) => {
    setPendingLassoPoints((current) => [...current, point]);
  };

  const finishLassoZone = () => {
    if (pendingLassoPoints.length < 3) {
      return;
    }
    executeCommand(addZoneLassoCommand(zoneName, pendingLassoPoints));
    setPendingLassoPoints([]);
    setZoneDrawingMode("NONE");
  };

  return {
    zoneDrawingMode,
    pendingZoneName,
    setPendingZoneName,
    pendingLassoPoints,
    beginRectZoneDrawing,
    beginLassoZoneDrawing,
    cancelZoneDrawing,
    createRectZone,
    appendLassoPoint,
    finishLassoZone,
  };
}
