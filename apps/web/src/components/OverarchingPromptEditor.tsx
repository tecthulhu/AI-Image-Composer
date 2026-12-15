import { useEffect, useRef, useState } from "react";

import type { SceneSpec } from "@ai-image-composer/shared";

export interface OverarchingPromptEditorValues {
  overarchingPrompt: string;
  negativePrompt: string;
  stylePreset: string;
}

interface OverarchingPromptEditorProps {
  scene: SceneSpec["scene"];
  onApply: (values: OverarchingPromptEditorValues) => void;
}

const STYLE_PRESETS = [
  "default",
  "cinematic",
  "photoreal",
  "illustration",
  "comic",
  "watercolor",
  "pixel_art",
] as const;

export function OverarchingPromptEditor({ scene, onApply }: OverarchingPromptEditorProps) {
  const [overarchingPrompt, setOverarchingPrompt] = useState(scene.overarching_prompt);
  const [negativePrompt, setNegativePrompt] = useState(scene.negative_prompt ?? "");
  const [stylePreset, setStylePreset] = useState(scene.style_preset ?? "default");
  const [dirty, setDirty] = useState(false);
  const latest = useRef({ overarchingPrompt, negativePrompt, stylePreset, dirty });
  latest.current = { overarchingPrompt, negativePrompt, stylePreset, dirty };

  useEffect(() => {
    setOverarchingPrompt(scene.overarching_prompt);
    setNegativePrompt(scene.negative_prompt ?? "");
    setStylePreset(scene.style_preset ?? "default");
    setDirty(false);
  }, [scene.overarching_prompt, scene.negative_prompt, scene.style_preset]);

  // Committed on blur and on "Apply", so generation never runs with unapplied text.
  const commit = (overrides: Partial<OverarchingPromptEditorValues> = {}) => {
    const { dirty: isDirty, ...values } = latest.current;
    if (!isDirty && Object.keys(overrides).length === 0) {
      return;
    }
    setDirty(false);
    onApply({ ...values, ...overrides });
  };

  return (
    <section className="prompt-editor">
      <h3>Scene Prompt</h3>
      <p>Apply updates as command entries so they remain undoable and versioned.</p>
      <label className="field-label" htmlFor="scene-overarching-prompt">
        Overarching Prompt
      </label>
      <textarea
        id="scene-overarching-prompt"
        className="prompt-input"
        value={overarchingPrompt}
        onChange={(event) => {
          setOverarchingPrompt(event.target.value);
          setDirty(true);
        }}
        onBlur={() => commit()}
        placeholder="Describe the scene..."
      />

      <label className="field-label" htmlFor="scene-negative-prompt">
        Negative Prompt
      </label>
      <textarea
        id="scene-negative-prompt"
        className="prompt-input"
        value={negativePrompt}
        onChange={(event) => {
          setNegativePrompt(event.target.value);
          setDirty(true);
        }}
        onBlur={() => commit()}
        placeholder="What should be avoided in the generation?"
      />

      <label className="field-label" htmlFor="scene-style-preset">
        Style Preset
      </label>
      <select
        id="scene-style-preset"
        className="prompt-select"
        value={stylePreset}
        onChange={(event) => {
          setStylePreset(event.target.value);
          commit({ stylePreset: event.target.value });
        }}
      >
        {STYLE_PRESETS.map((preset) => (
          <option key={preset} value={preset}>
            {preset}
          </option>
        ))}
      </select>

      <button type="button" className="button-link" onClick={() => commit()} disabled={!dirty}>
        Apply Scene Prompt
      </button>
      {dirty ? (
        <p className="field-hint" aria-live="polite">
          Unapplied changes are applied when you leave the field.
        </p>
      ) : null}
    </section>
  );
}
