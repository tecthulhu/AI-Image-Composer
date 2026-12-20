import type { SceneObject, SceneSpec } from "@ai-image-composer/shared";

import {
  addLayerCommand,
  addObjectCommand,
  duplicateObjectCommand,
  moveObjectCommand,
  moveObjectZOrderCommand,
  removeObjectCommand,
  renameObjectCommand,
  rotateObjectCommand,
  scaleObjectCommand,
  setObjectAnchoredCommand,
  type SceneCommand,
} from "../../state/commands";
import type { ObjectPreset } from "./constants";

function createObjectId() {
  return `obj_${Math.random().toString(36).slice(2, 10)}`;
}

function createLayerId() {
  return `layer_${Math.random().toString(36).slice(2, 10)}`;
}

interface ObjectActionOptions {
  sceneSpec: SceneSpec;
  objectLayer: SceneSpec["layers"][number] | undefined;
  selectedObject: SceneObject | null;
  executeCommand: (command: SceneCommand) => void;
  setSelectedObjectId: (objectId: string | null) => void;
  setJobFeedback: (message: string) => void;
}

/** Create, transform and manage objects (the object tools panel's actions). */
export function useObjectActions({
  sceneSpec,
  objectLayer,
  selectedObject,
  executeCommand,
  setSelectedObjectId,
  setJobFeedback,
}: ObjectActionOptions) {
  const addObject = () => {
    if (!objectLayer) {
      return;
    }
    executeCommand(addObjectCommand(objectLayer.id, `Object ${sceneSpec.objects.length + 1}`));
  };

  const addPresetObject = (preset: ObjectPreset) => {
    if (!objectLayer) {
      return;
    }
    const layerId = createLayerId();
    const objectId = createObjectId();
    executeCommand(addLayerCommand(`${preset.label} Layer`, "OBJECT", { layerId }));
    executeCommand(
      addObjectCommand(layerId, preset.name, {
        objectId,
        kind: preset.kind,
        prompt: preset.prompt,
        width: preset.width,
        height: preset.height,
      }),
    );
    setSelectedObjectId(objectId);
    setJobFeedback(
      `${preset.label} added on its own layer. Generate wireframe to place and anchor it in the scene.`,
    );
  };

  const renameSelected = (name: string) => {
    if (!selectedObject || !name.trim()) {
      return;
    }
    executeCommand(renameObjectCommand(selectedObject.id, name));
  };

  const duplicateSelected = () => {
    if (selectedObject) {
      executeCommand(duplicateObjectCommand(selectedObject.id));
    }
  };

  const removeSelected = () => {
    if (!selectedObject) {
      return;
    }
    executeCommand(removeObjectCommand(selectedObject.id));
    setSelectedObjectId(null);
  };

  /** Transforms are refused for anchored objects, with an explanation. */
  const unlessAnchored = (verb: string, apply: (object: SceneObject) => void) => {
    if (!selectedObject) {
      return;
    }
    if (selectedObject.metadata?.anchored) {
      setJobFeedback(`${selectedObject.name} is anchored. Unanchor to ${verb}.`);
      return;
    }
    apply(selectedObject);
  };

  const move = (deltaX: number, deltaY: number) =>
    unlessAnchored("move", (object) =>
      executeCommand(moveObjectCommand(object.id, deltaX, deltaY)),
    );
  const rotate = (deltaDeg: number) =>
    unlessAnchored("rotate", (object) => executeCommand(rotateObjectCommand(object.id, deltaDeg)));
  const scale = (multiplier: number) =>
    unlessAnchored("scale", (object) => executeCommand(scaleObjectCommand(object.id, multiplier)));

  const toggleAnchor = () => {
    if (!selectedObject) {
      return;
    }
    const anchored = selectedObject.metadata?.anchored === true;
    executeCommand(setObjectAnchoredCommand(selectedObject.id, !anchored));
    setJobFeedback(
      !anchored
        ? `${selectedObject.name} anchored in place.`
        : `${selectedObject.name} unanchored and movable.`,
    );
  };

  const zOrder = (direction: "UP" | "DOWN") => {
    if (selectedObject) {
      executeCommand(moveObjectZOrderCommand(selectedObject.id, direction));
    }
  };

  return {
    addObject,
    addPresetObject,
    renameSelected,
    duplicateSelected,
    removeSelected,
    move,
    rotate,
    scale,
    toggleAnchor,
    zOrder,
  };
}

export type ObjectActions = ReturnType<typeof useObjectActions>;
