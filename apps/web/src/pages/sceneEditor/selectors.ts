/**
 * Pure derivations for the scene editor: artifact lookups, render ordering and
 * progress, the readiness checklist, and status-message tones.
 */
import type { SceneObject, SceneSpec } from "@ai-image-composer/shared";

import type { JobRead } from "../../api/jobs";

export type StatusTone = "info" | "success" | "warning" | "error";

export interface RenderProgress {
  total: number;
  succeeded: number;
  running: number;
  queued: number;
  failed: number;
  missing: number;
}

export interface ChecklistItem {
  id: string;
  label: string;
  done: boolean;
}

/** Wireframe artifact the user explicitly picked for each object. */
export function preferredWireframes(objects: SceneObject[]): Record<string, string> {
  return Object.fromEntries(
    objects
      .map((object) => {
        const artifactId = object.metadata?.preferred_wireframe_artifact_id;
        if (typeof artifactId !== "string" || artifactId.length === 0) {
          return null;
        }
        return [object.id, artifactId] as const;
      })
      .filter((entry): entry is readonly [string, string] => Boolean(entry)),
  );
}

/** Objects on visible OBJECT layers, bottom-to-top (layer order, then z-index). */
export function renderOrderedObjects(sceneSpec: SceneSpec): SceneObject[] {
  const visibleObjectLayerIds = new Set(
    sceneSpec.layers
      .filter((layer) => layer.visible && layer.type === "OBJECT")
      .map((layer) => layer.id),
  );
  const layerOrder = new Map(sceneSpec.layers.map((layer) => [layer.id, layer.order]));

  return [...sceneSpec.objects]
    .filter((object) => visibleObjectLayerIds.has(object.layer_id))
    .sort((left, right) => {
      const leftLayerOrder = layerOrder.get(left.layer_id) ?? 0;
      const rightLayerOrder = layerOrder.get(right.layer_id) ?? 0;
      if (leftLayerOrder !== rightLayerOrder) {
        return leftLayerOrder - rightLayerOrder;
      }
      return (left.transform?.z_index ?? 0) - (right.transform?.z_index ?? 0);
    });
}

export function latestObjectRenderJobs(jobs: JobRead[]): Map<string, JobRead> {
  const latestByObjectId = new Map<string, JobRead>();
  jobs.forEach((job) => {
    if (job.job_type !== "OBJECT_RENDER") {
      return;
    }
    const targetObjectId = job.input.target_object_id;
    if (typeof targetObjectId !== "string" || targetObjectId.length === 0) {
      return;
    }
    const existing = latestByObjectId.get(targetObjectId);
    const currentCreatedAtMs = job.created_at ? Date.parse(job.created_at) : 0;
    const existingCreatedAtMs = existing?.created_at ? Date.parse(existing.created_at) : -1;
    if (!existing || currentCreatedAtMs >= existingCreatedAtMs) {
      latestByObjectId.set(targetObjectId, job);
    }
  });
  return latestByObjectId;
}

export function renderProgress(
  objects: SceneObject[],
  latestRenderJobs: Map<string, JobRead>,
): RenderProgress {
  const progress: RenderProgress = {
    total: objects.length,
    succeeded: 0,
    running: 0,
    queued: 0,
    failed: 0,
    missing: 0,
  };
  objects.forEach((object) => {
    const job = latestRenderJobs.get(object.id);
    if (!job) {
      progress.missing += 1;
    } else if (job.status === "SUCCEEDED") {
      progress.succeeded += 1;
    } else if (job.status === "RUNNING") {
      progress.running += 1;
    } else if (job.status === "QUEUED") {
      progress.queued += 1;
    } else if (job.status === "FAILED") {
      progress.failed += 1;
    } else {
      progress.missing += 1;
    }
  });
  return progress;
}

export function flowChecklist(input: {
  overarchingPrompt: string;
  blockingArtifactId: string | null;
  stagedObjectCount: number;
  objectsWithWireframeCount: number;
  anchoredObjectCount: number;
  finalCompositeArtifactId: string | null;
}): ChecklistItem[] {
  const staged = input.stagedObjectCount;
  return [
    {
      id: "prompt",
      label: "Overarching prompt set",
      done: input.overarchingPrompt.trim().length > 0,
    },
    { id: "blocking", label: "Blocking layer generated", done: Boolean(input.blockingArtifactId) },
    { id: "objects", label: "At least 3 objects staged", done: staged >= 3 },
    {
      id: "wireframes",
      label: "Wireframes selected/generated for staged objects",
      done: staged > 0 && input.objectsWithWireframeCount === staged,
    },
    {
      id: "anchors",
      label: "All staged objects anchored",
      done: staged > 0 && input.anchoredObjectCount === staged,
    },
    {
      id: "composite",
      label: "Composite/refine output generated",
      done: Boolean(input.finalCompositeArtifactId),
    },
  ];
}

export function persistTone(message: string): StatusTone {
  const text = message.toLowerCase();
  if (text.includes("failed")) {
    return "error";
  }
  if (text.includes("saving")) {
    return "info";
  }
  if (text.includes("saved")) {
    return "success";
  }
  return "info";
}

export function jobFeedbackTone(message: string): StatusTone {
  const text = message.toLowerCase();
  if (text.includes("failed") || text.includes("error")) {
    return "error";
  }
  if (
    text.includes("select ") ||
    text.includes("no ") ||
    text.includes("anchor all") ||
    text.includes("missing")
  ) {
    return "warning";
  }
  if (
    text.includes("queued") ||
    text.includes("selected") ||
    text.includes("anchored") ||
    text.includes("completed")
  ) {
    return "success";
  }
  return "info";
}

export function sceneLoadTone(message: string): StatusTone {
  const text = message.toLowerCase();
  if (text.includes("loading")) {
    return "info";
  }
  if (text.includes("using local scene seed")) {
    return "warning";
  }
  if (text.includes("failed")) {
    return "error";
  }
  return "success";
}
