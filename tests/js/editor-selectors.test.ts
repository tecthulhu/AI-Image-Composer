import { describe, expect, it } from "vitest";

import type { JobRead } from "../../apps/web/src/api/jobs";
import {
  flowChecklist,
  jobFeedbackTone,
  latestObjectRenderJobs,
  persistTone,
  preferredWireframes,
  renderOrderedObjects,
  renderProgress,
  sceneLoadTone,
} from "../../apps/web/src/pages/sceneEditor/selectors";
import { createEmptySceneSpec, type SceneSpec } from "../../packages/shared/src/scenespec";

type SceneObject = SceneSpec["objects"][number];

function object(id: string, layerId: string, zIndex: number, metadata = {}): SceneObject {
  return {
    id,
    layer_id: layerId,
    name: id,
    kind: "prop",
    prompt: "",
    negative_prompt: "",
    transform: {
      x: 0,
      y: 0,
      scale_x: 1,
      scale_y: 1,
      rotation_deg: 0,
      z_index: zIndex,
      anchor: "top_left",
      width: 10,
      height: 10,
    },
    wireframe: null,
    render: null,
    status: "DRAFT",
    metadata,
  };
}

function job(overrides: Partial<JobRead>): JobRead {
  return {
    id: "job",
    scene_id: "s",
    job_type: "OBJECT_RENDER",
    status: "SUCCEEDED",
    priority: 0,
    input: {},
    output_artifact_ids: [],
    logs: [],
    input_hash: null,
    error: null,
    started_at: null,
    finished_at: null,
    created_at: null,
    attempts: 1,
    max_attempts: 3,
    available_at: null,
    depends_on_job_ids: [],
    ...overrides,
  };
}

describe("editor selectors", () => {
  it("orders visible object-layer objects bottom-to-top by layer then z-index", () => {
    const spec = createEmptySceneSpec("s", "S");
    spec.layers = [
      {
        id: "top",
        type: "OBJECT",
        name: "Top",
        order: 2,
        visible: true,
        locked: false,
        metadata: {},
      },
      {
        id: "bottom",
        type: "OBJECT",
        name: "Bot",
        order: 1,
        visible: true,
        locked: false,
        metadata: {},
      },
      {
        id: "hidden",
        type: "OBJECT",
        name: "Hid",
        order: 0,
        visible: false,
        locked: false,
        metadata: {},
      },
    ];
    spec.objects = [
      object("a", "top", 0),
      object("b", "bottom", 5),
      object("c", "bottom", 1),
      object("d", "hidden", 0),
    ];

    expect(renderOrderedObjects(spec).map((o) => o.id)).toEqual(["c", "b", "a"]);
  });

  it("maps explicitly preferred wireframes only", () => {
    const objects = [
      object("a", "l", 0, { preferred_wireframe_artifact_id: "art_a" }),
      object("b", "l", 0, { preferred_wireframe_artifact_id: "" }),
      object("c", "l", 0),
    ];

    expect(preferredWireframes(objects)).toEqual({ a: "art_a" });
  });

  it("tracks the latest render job per object and summarises progress", () => {
    const jobs = [
      job({
        id: "old",
        input: { target_object_id: "a" },
        status: "FAILED",
        created_at: "2026-01-01T00:00:00Z",
      }),
      job({
        id: "new",
        input: { target_object_id: "a" },
        status: "SUCCEEDED",
        created_at: "2026-01-02T00:00:00Z",
      }),
      job({ id: "b1", input: { target_object_id: "b" }, status: "RUNNING" }),
      job({ id: "sk", job_type: "SKETCH", input: { target_object_id: "c" } }),
    ];
    const latest = latestObjectRenderJobs(jobs);

    expect(latest.get("a")?.id).toBe("new");
    expect(latest.has("c")).toBe(false);
    const objects = ["a", "b", "c"].map((id) => object(id, "l", 0));
    expect(renderProgress(objects, latest)).toEqual({
      total: 3,
      succeeded: 1,
      running: 1,
      queued: 0,
      failed: 0,
      missing: 1,
    });
  });

  it("builds the readiness checklist", () => {
    const items = flowChecklist({
      overarchingPrompt: "  a party  ",
      blockingArtifactId: null,
      stagedObjectCount: 3,
      objectsWithWireframeCount: 3,
      anchoredObjectCount: 2,
      finalCompositeArtifactId: "art_c",
    });

    expect(Object.fromEntries(items.map((item) => [item.id, item.done]))).toEqual({
      prompt: true,
      blocking: false,
      objects: true,
      wireframes: true,
      anchors: false,
      composite: true,
    });
  });

  it("derives status tones from messages", () => {
    expect(persistTone("Auto-save failed: offline")).toBe("error");
    expect(persistTone("Auto-saving scene spec...")).toBe("info");
    expect(persistTone("Auto-saved at 10:00.")).toBe("success");
    expect(jobFeedbackTone("Layered render queue failed: x")).toBe("error");
    expect(jobFeedbackTone("Select an object before submitting a SKETCH job.")).toBe("warning");
    expect(jobFeedbackTone("Queued SKETCH as job_1 (status: QUEUED).")).toBe("success");
    expect(sceneLoadTone("Loading scene from API...")).toBe("info");
    expect(sceneLoadTone("Using local scene seed: offline")).toBe("warning");
    expect(sceneLoadTone("Scene loaded from API.")).toBe("success");
  });
});
