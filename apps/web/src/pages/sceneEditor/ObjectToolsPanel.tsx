import { useEffect, useState } from "react";
import type { SceneObject } from "@ai-image-composer/shared";

import { OBJECT_PRESETS } from "./constants";
import type { ObjectActions } from "./useObjectActions";

interface ObjectToolsPanelProps {
  selectedObject: SceneObject | null;
  canAddObjects: boolean;
  disabled: boolean;
  actions: ObjectActions;
}

/** Object creation (generic + presets), transforms, rename/duplicate/delete/anchor. */
export function ObjectToolsPanel({
  selectedObject,
  canAddObjects,
  disabled,
  actions,
}: ObjectToolsPanelProps) {
  const [nameDraft, setNameDraft] = useState("");
  useEffect(() => {
    setNameDraft(selectedObject?.name ?? "");
  }, [selectedObject?.id, selectedObject?.name]);

  const objectControlsDisabled = !selectedObject || disabled;
  const transformButtons: Array<{ label: string; onClick: () => void }[]> = [
    [
      { label: "Left", onClick: () => actions.move(-12, 0) },
      { label: "Right", onClick: () => actions.move(12, 0) },
      { label: "Up", onClick: () => actions.move(0, -12) },
      { label: "Down", onClick: () => actions.move(0, 12) },
    ],
    [
      { label: "Rotate -15", onClick: () => actions.rotate(-15) },
      { label: "Rotate +15", onClick: () => actions.rotate(15) },
      { label: "Scale -10%", onClick: () => actions.scale(0.9) },
      { label: "Scale +10%", onClick: () => actions.scale(1.1) },
    ],
    [
      { label: "Send Back", onClick: () => actions.zOrder("DOWN") },
      { label: "Bring Front", onClick: () => actions.zOrder("UP") },
    ],
  ];

  return (
    <>
      <section className="object-tools">
        <h3>Object Creation</h3>
        <div className="tool-row">
          <button
            type="button"
            className="button-link"
            onClick={actions.addObject}
            disabled={!canAddObjects || disabled}
          >
            Add Generic Object
          </button>
        </div>
        <div className="tool-row">
          {OBJECT_PRESETS.map((preset) => (
            <button
              key={preset.id}
              type="button"
              className="mini-button"
              onClick={() => actions.addPresetObject(preset)}
              disabled={!canAddObjects || disabled}
            >
              + {preset.label}
            </button>
          ))}
        </div>
      </section>
      <div className="object-tools">
        <h3>Object Transform</h3>
        <p>{selectedObject ? `Selected: ${selectedObject.name}` : "Select an object in canvas."}</p>
        {transformButtons.map((row, rowIndex) => (
          <div className="tool-row" key={`transform-row-${rowIndex}`}>
            {row.map((button) => (
              <button
                key={button.label}
                type="button"
                className="mini-button"
                onClick={button.onClick}
                disabled={objectControlsDisabled}
              >
                {button.label}
              </button>
            ))}
          </div>
        ))}
        <div className="tool-row object-manage-row">
          <input
            className="text-input object-name-input"
            aria-label="Selected object name"
            value={nameDraft}
            onChange={(event) => setNameDraft(event.target.value)}
            placeholder="Selected object name"
            disabled={objectControlsDisabled}
          />
          <button
            type="button"
            className="mini-button"
            onClick={() => actions.renameSelected(nameDraft)}
            disabled={objectControlsDisabled || !nameDraft.trim()}
          >
            Rename
          </button>
          <button
            type="button"
            className="mini-button"
            onClick={actions.duplicateSelected}
            disabled={objectControlsDisabled}
          >
            Duplicate
          </button>
          <button
            type="button"
            className="mini-button"
            onClick={actions.removeSelected}
            disabled={objectControlsDisabled}
          >
            Delete
          </button>
          <button
            type="button"
            className="mini-button"
            onClick={actions.toggleAnchor}
            disabled={objectControlsDisabled}
          >
            {selectedObject?.metadata?.anchored ? "Unanchor" : "Anchor"}
          </button>
        </div>
        <p className="shortcut-hint">
          Shortcuts: Cmd/Ctrl+Z Undo, Cmd/Ctrl+Shift+Z Redo, Cmd/Ctrl+D Duplicate, Del Remove,
          Arrows Move, Shift+Arrows Fast Move.
        </p>
      </div>
    </>
  );
}
