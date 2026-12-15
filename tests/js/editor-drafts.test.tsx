// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { createEmptySceneSpec, type SceneSpec } from "../../packages/shared/src/scenespec";
import { ObjectPromptEditor } from "../../apps/web/src/components/ObjectPromptEditor";
import { OverarchingPromptEditor } from "../../apps/web/src/components/OverarchingPromptEditor";
import { ZoneEditor } from "../../apps/web/src/components/ZoneEditor";

afterEach(cleanup);

type SceneObject = SceneSpec["objects"][number];

function object(id: string, prompt: string): SceneObject {
  return {
    id,
    layer_id: "layer_1",
    name: id,
    kind: "prop",
    prompt,
    negative_prompt: "",
  } as SceneObject;
}

describe("ObjectPromptEditor", () => {
  it("commits typed text on blur", () => {
    const onApply = vi.fn();
    render(<ObjectPromptEditor selectedObject={object("obj_a", "old")} onApply={onApply} />);

    const prompt = screen.getByLabelText("Prompt");
    fireEvent.change(prompt, { target: { value: "a red boat" } });
    fireEvent.blur(prompt);

    expect(onApply).toHaveBeenCalledWith({
      objectId: "obj_a",
      prompt: "a red boat",
      negativePrompt: "",
    });
  });

  it("applies unapplied text to the object it was written for when selection changes", () => {
    const onApply = vi.fn();
    const { rerender } = render(
      <ObjectPromptEditor selectedObject={object("obj_a", "old")} onApply={onApply} />,
    );
    fireEvent.change(screen.getByLabelText("Prompt"), { target: { value: "edited for A" } });

    // Clicking another object on the canvas changes selection before the blur event.
    rerender(<ObjectPromptEditor selectedObject={object("obj_b", "b prompt")} onApply={onApply} />);

    expect(onApply).toHaveBeenCalledTimes(1);
    expect(onApply).toHaveBeenCalledWith(
      expect.objectContaining({ objectId: "obj_a", prompt: "edited for A" }),
    );
    expect((screen.getByLabelText("Prompt") as HTMLTextAreaElement).value).toBe("b prompt");

    // The late blur must not re-apply anything (to either object).
    fireEvent.blur(screen.getByLabelText("Prompt"));
    expect(onApply).toHaveBeenCalledTimes(1);
  });

  it("does not apply when nothing changed", () => {
    const onApply = vi.fn();
    render(<ObjectPromptEditor selectedObject={object("obj_a", "old")} onApply={onApply} />);

    fireEvent.blur(screen.getByLabelText("Prompt"));

    expect(onApply).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Apply Object Prompt" })).toHaveProperty(
      "disabled",
      true,
    );
  });
});

describe("OverarchingPromptEditor", () => {
  const scene = {
    id: "scene_1",
    title: "S",
    overarching_prompt: "old",
    negative_prompt: "",
    style_preset: "default",
    created_at: null,
    updated_at: null,
  };

  it("commits on blur and applies style changes immediately", () => {
    const onApply = vi.fn();
    render(<OverarchingPromptEditor scene={scene} onApply={onApply} />);

    const prompt = screen.getByLabelText("Overarching Prompt");
    fireEvent.change(prompt, { target: { value: "a harbor at dawn" } });
    fireEvent.blur(prompt);
    expect(onApply).toHaveBeenLastCalledWith({
      overarchingPrompt: "a harbor at dawn",
      negativePrompt: "",
      stylePreset: "default",
    });

    fireEvent.change(screen.getByLabelText("Style Preset"), { target: { value: "watercolor" } });
    expect(onApply).toHaveBeenLastCalledWith(
      expect.objectContaining({ stylePreset: "watercolor" }),
    );
  });
});

describe("ZoneEditor", () => {
  function specWithZone(): SceneSpec {
    const spec = createEmptySceneSpec("scene_1", "Zones");
    spec.zones = [
      {
        id: "zone_1",
        name: "Left",
        selection_mode: "AUTO",
        shape: { type: "rect", x: 10, y: 10, width: 100, height: 80, points: [] },
        included_object_ids: [],
        guidance_prompt: "",
        negative_prompt: "",
      },
    ] as SceneSpec["zones"];
    return spec;
  }

  const props = {
    executeCommand: vi.fn(),
    drawingMode: "NONE" as const,
    pendingZoneName: "",
    pendingLassoPoints: [],
    onZoneNameChange: vi.fn(),
    onStartRect: vi.fn(),
    onStartLasso: vi.fn(),
    onFinishLasso: vi.fn(),
    onCancelDrawing: vi.fn(),
  };

  it("keeps an unapplied draft when an unrelated edit clones the spec", () => {
    const spec = specWithZone();
    const { rerender } = render(<ZoneEditor sceneSpec={spec} {...props} />);
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Renamed zone" } });

    // Any command deep-clones the spec: same zone values, new object identities.
    rerender(<ZoneEditor sceneSpec={structuredClone(spec)} {...props} />);

    expect((screen.getByLabelText("Name") as HTMLInputElement).value).toBe("Renamed zone");
  });

  it("reloads the draft when the zone itself changes", () => {
    const spec = specWithZone();
    const { rerender } = render(<ZoneEditor sceneSpec={spec} {...props} />);
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Draft" } });

    const changed = structuredClone(spec);
    changed.zones[0]!.name = "Applied elsewhere";
    rerender(<ZoneEditor sceneSpec={changed} {...props} />);

    expect((screen.getByLabelText("Name") as HTMLInputElement).value).toBe("Applied elsewhere");
  });
});
