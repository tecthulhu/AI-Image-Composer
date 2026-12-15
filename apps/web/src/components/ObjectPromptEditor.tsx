import { useEffect, useRef, useState } from "react";

import type { SceneSpec } from "@ai-image-composer/shared";

export interface ObjectPromptEditorValues {
  /** The object the draft was written for (may no longer be the selected one). */
  objectId: string;
  prompt: string;
  negativePrompt: string;
}

interface ObjectPromptEditorProps {
  selectedObject: SceneSpec["objects"][number] | null;
  onApply: (values: ObjectPromptEditorValues) => void;
}

interface Draft {
  objectId: string | null;
  prompt: string;
  negativePrompt: string;
  dirty: boolean;
}

function draftFor(object: SceneSpec["objects"][number] | null): Draft {
  return {
    objectId: object?.id ?? null,
    prompt: object?.prompt ?? "",
    negativePrompt: object?.negative_prompt ?? "",
    dirty: false,
  };
}

/**
 * Edits are committed on blur, on "Apply", and when the selection changes, so typed
 * text is never silently dropped and generation always sees it. Commits are tagged
 * with the object they were written for: clicking another object on the canvas
 * changes the selection *before* the textarea blurs.
 */
export function ObjectPromptEditor({ selectedObject, onApply }: ObjectPromptEditorProps) {
  const [draft, setDraft] = useState<Draft>(() => draftFor(selectedObject));
  const draftRef = useRef(draft);
  draftRef.current = draft;
  const onApplyRef = useRef(onApply);
  onApplyRef.current = onApply;

  const commit = () => {
    const current = draftRef.current;
    if (!current.dirty || !current.objectId) {
      return;
    }
    const next = { ...current, dirty: false };
    draftRef.current = next;
    setDraft(next);
    onApplyRef.current({
      objectId: current.objectId,
      prompt: current.prompt,
      negativePrompt: current.negativePrompt,
    });
  };

  const selectedId = selectedObject?.id ?? null;
  const selectedPrompt = selectedObject?.prompt;
  const selectedNegative = selectedObject?.negative_prompt;
  useEffect(() => {
    // Selection changed: save the previous object's unapplied edits first.
    if (draftRef.current.objectId !== selectedId) {
      commit();
    }
    // Reload from the scene (also picks up undo/redo and the result of a commit).
    const next = draftFor(selectedObject);
    draftRef.current = next;
    setDraft(next);
  }, [selectedId, selectedPrompt, selectedNegative]);

  if (!selectedObject) {
    return (
      <section className="object-prompt-editor">
        <h3>Object Prompt</h3>
        <p>Select an object in the canvas to edit its prompt fields.</p>
      </section>
    );
  }

  const edit = (patch: Partial<Pick<Draft, "prompt" | "negativePrompt">>) => {
    const next = { ...draftRef.current, ...patch, dirty: true };
    draftRef.current = next;
    setDraft(next);
  };

  return (
    <section className="object-prompt-editor">
      <h3>Object Prompt</h3>
      <p>Selected: {selectedObject.name}</p>
      <label className="field-label" htmlFor="object-prompt">
        Prompt
      </label>
      <textarea
        id="object-prompt"
        className="prompt-input"
        value={draft.prompt}
        onChange={(event) => edit({ prompt: event.target.value })}
        onBlur={commit}
        placeholder="Describe this object..."
      />

      <label className="field-label" htmlFor="object-negative-prompt">
        Negative Prompt
      </label>
      <textarea
        id="object-negative-prompt"
        className="prompt-input"
        value={draft.negativePrompt}
        onChange={(event) => edit({ negativePrompt: event.target.value })}
        onBlur={commit}
        placeholder="What should be avoided for this object?"
      />

      <button type="button" className="button-link" onClick={commit} disabled={!draft.dirty}>
        Apply Object Prompt
      </button>
      {draft.dirty ? (
        <p className="field-hint" aria-live="polite">
          Unapplied changes are applied when you leave the field.
        </p>
      ) : null}
    </section>
  );
}
