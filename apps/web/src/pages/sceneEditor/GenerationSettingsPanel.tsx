import type { SceneSpec } from "@ai-image-composer/shared";

import {
  setHarmonizationStrengthCommand,
  setLightingProfileCommand,
  setPalettePresetCommand,
  setRefineStrengthCommand,
  type SceneCommand,
} from "../../state/commands";
import { LIGHTING_PROFILES, PALETTE_PRESETS } from "./constants";

interface GenerationSettingsPanelProps {
  defaults: SceneSpec["settings"]["defaults"];
  executeCommand: (command: SceneCommand) => void;
}

export function GenerationSettingsPanel({
  defaults,
  executeCommand,
}: GenerationSettingsPanelProps) {
  const refineStrength = defaults.refine_strength ?? 0.25;
  const palettePreset = defaults.palette_preset ?? "balanced_warm";
  const lightingProfile = defaults.lighting_profile ?? "soft_indoor";
  const harmonizationStrength = defaults.harmonization_strength ?? 0.6;

  return (
    <section className="generation-settings">
      <h3>Generation Settings</h3>
      <label className="field-label" htmlFor="palette-preset">
        Palette Preset
      </label>
      <select
        id="palette-preset"
        className="prompt-select"
        value={palettePreset}
        onChange={(event) => executeCommand(setPalettePresetCommand(event.target.value))}
      >
        {PALETTE_PRESETS.map((preset) => (
          <option key={preset.value} value={preset.value}>
            {preset.label}
          </option>
        ))}
      </select>
      <label className="field-label" htmlFor="lighting-profile">
        Lighting Profile
      </label>
      <select
        id="lighting-profile"
        className="prompt-select"
        value={lightingProfile}
        onChange={(event) => executeCommand(setLightingProfileCommand(event.target.value))}
      >
        {LIGHTING_PROFILES.map((profile) => (
          <option key={profile.value} value={profile.value}>
            {profile.label}
          </option>
        ))}
      </select>
      <label className="field-label" htmlFor="harmonization-strength">
        Harmonization Strength: {harmonizationStrength.toFixed(2)}
      </label>
      <input
        id="harmonization-strength"
        type="range"
        min={0}
        max={1}
        step={0.05}
        value={harmonizationStrength}
        onChange={(event) =>
          executeCommand(setHarmonizationStrengthCommand(Number(event.target.value)))
        }
      />
      <label className="field-label" htmlFor="refine-strength">
        Refine Strength: {refineStrength.toFixed(2)}
      </label>
      <input
        id="refine-strength"
        type="range"
        min={0}
        max={1}
        step={0.05}
        value={refineStrength}
        onChange={(event) => executeCommand(setRefineStrengthCommand(Number(event.target.value)))}
      />
    </section>
  );
}
