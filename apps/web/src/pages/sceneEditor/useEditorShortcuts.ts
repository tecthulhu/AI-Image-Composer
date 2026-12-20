import { useEffect } from "react";
import type { SceneObject } from "@ai-image-composer/shared";

import {
  duplicateObjectCommand,
  moveObjectCommand,
  removeObjectCommand,
  type SceneCommand,
} from "../../state/commands";

interface EditorShortcutOptions {
  /** Edits made while the scene is loading (or failed to load) would never be saved. */
  disabled: boolean;
  selectedObject: SceneObject | null;
  executeCommand: (command: SceneCommand) => void;
  undo: () => void;
  redo: () => void;
  onObjectRemoved: () => void;
  onEscape: () => void;
}

export function useEditorShortcuts({
  disabled,
  selectedObject,
  executeCommand,
  undo,
  redo,
  onObjectRemoved,
  onEscape,
}: EditorShortcutOptions) {
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (disabled) {
        return;
      }
      const target = event.target;
      if (
        target instanceof HTMLElement &&
        (target.isContentEditable ||
          target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT")
      ) {
        return;
      }

      const key = event.key.toLowerCase();
      const withMeta = event.metaKey || event.ctrlKey;
      const moveStep = event.shiftKey ? 24 : 12;

      if (withMeta && key === "z") {
        event.preventDefault();
        if (event.shiftKey) {
          redo();
        } else {
          undo();
        }
        return;
      }
      if (withMeta && key === "y") {
        event.preventDefault();
        redo();
        return;
      }
      if (withMeta && key === "d" && selectedObject) {
        event.preventDefault();
        executeCommand(duplicateObjectCommand(selectedObject.id));
        return;
      }
      if ((key === "backspace" || key === "delete") && selectedObject) {
        event.preventDefault();
        executeCommand(removeObjectCommand(selectedObject.id));
        onObjectRemoved();
        return;
      }
      if (key === "escape") {
        onEscape();
        return;
      }
      if (!selectedObject) {
        return;
      }

      if (event.key === "ArrowLeft") {
        event.preventDefault();
        executeCommand(moveObjectCommand(selectedObject.id, -moveStep, 0));
      } else if (event.key === "ArrowRight") {
        event.preventDefault();
        executeCommand(moveObjectCommand(selectedObject.id, moveStep, 0));
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        executeCommand(moveObjectCommand(selectedObject.id, 0, -moveStep));
      } else if (event.key === "ArrowDown") {
        event.preventDefault();
        executeCommand(moveObjectCommand(selectedObject.id, 0, moveStep));
      }
    };

    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [disabled, executeCommand, onEscape, onObjectRemoved, redo, selectedObject, undo]);
}
