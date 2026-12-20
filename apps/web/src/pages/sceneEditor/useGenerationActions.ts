import { useState } from "react";
import type { SceneObject, SceneSpec } from "@ai-image-composer/shared";

import { buildGenerationInput, createJob, type SupportedJobType } from "../../api/jobs";
import { setObjectPreferredWireframeCommand, type SceneCommand } from "../../state/commands";
import type { EditorDerivedState } from "./useEditorDerivedState";

type GenerationInputOptions = {
  targetObjectId?: string;
  sourceArtifactId?: string;
  wireframeArtifactId?: string;
  generationMode?: "OBJECT" | "BLOCKING";
};

interface GenerationActionOptions {
  sceneSpec: SceneSpec;
  selectedObject: SceneObject | null;
  derived: EditorDerivedState;
  executeCommand: (command: SceneCommand) => void;
  persistNow: (spec: SceneSpec) => Promise<void>;
  setPersistMessage: (message: string) => void;
}

/** Queueing generation jobs: single jobs, wireframe cycles/variants, the ordered pipeline. */
export function useGenerationActions({
  sceneSpec,
  selectedObject,
  derived,
  executeCommand,
  persistNow,
  setPersistMessage,
}: GenerationActionOptions) {
  const [activeSubmission, setActiveSubmission] = useState<SupportedJobType | null>(null);
  const [jobFeedback, setJobFeedback] = useState("No generation jobs submitted yet.");
  const { finalCompositeArtifactId, renderOrderedObjects, wireframeFor } = derived;

  const queueGenerationJob = async (
    jobType: SupportedJobType,
    inputOptions?: GenerationInputOptions,
    dependsOnJobIds?: string[],
  ) =>
    createJob({
      scene_id: sceneSpec.scene.id,
      job_type: jobType,
      input: buildGenerationInput(sceneSpec, inputOptions),
      depends_on_job_ids: dependsOnJobIds,
    });

  /** Persist the scene, run `queue`, and report progress/failure in the job feedback. */
  const runSubmission = async (
    kind: SupportedJobType,
    startMessage: string,
    failurePrefix: string,
    queue: () => Promise<string>,
  ) => {
    setActiveSubmission(kind);
    setJobFeedback(startMessage);
    try {
      await persistNow(sceneSpec);
      setJobFeedback(await queue());
    } catch (error) {
      const message = error instanceof Error ? error.message : "Unknown error";
      setJobFeedback(`${failurePrefix}: ${message}`);
    } finally {
      setActiveSubmission(null);
    }
  };

  const submitGenerationJob = async (
    jobType: SupportedJobType,
    options?: { allowSceneSketch?: boolean; targetObjectId?: string },
  ) => {
    const targetObjectId = options?.targetObjectId ?? selectedObject?.id;
    if (jobType === "SKETCH" && !options?.allowSceneSketch && !targetObjectId) {
      setJobFeedback("Select an object before submitting a SKETCH job.");
      return;
    }
    if (jobType === "OBJECT_RENDER" && !targetObjectId) {
      setJobFeedback("Select an object before submitting an OBJECT_RENDER job.");
      return;
    }
    if (jobType === "ZONE_RENDER" && sceneSpec.zones.length === 0) {
      setJobFeedback("Define at least one zone before submitting a ZONE_RENDER job.");
      return;
    }
    if (jobType === "REFINE" && !finalCompositeArtifactId) {
      setJobFeedback("Generate a composite or zone render before submitting a REFINE job.");
      return;
    }

    await runSubmission(
      jobType,
      `Submitting ${jobType} job...`,
      "Job submission failed",
      async () => {
        const inputOptions: GenerationInputOptions = {};
        if (jobType === "SKETCH") {
          if (targetObjectId) {
            inputOptions.targetObjectId = targetObjectId;
            inputOptions.generationMode = "OBJECT";
          } else {
            inputOptions.generationMode = "BLOCKING";
          }
        }
        if (jobType === "OBJECT_RENDER" && targetObjectId) {
          inputOptions.targetObjectId = targetObjectId;
          inputOptions.wireframeArtifactId = wireframeFor(targetObjectId);
        }
        if (jobType === "REFINE" && finalCompositeArtifactId) {
          inputOptions.sourceArtifactId = finalCompositeArtifactId;
        }
        const job = await queueGenerationJob(jobType, inputOptions);
        setPersistMessage("Scene snapshot persisted for queued job.");
        return `Queued ${job.job_type} as ${job.id} (status: ${job.status}).`;
      },
    );
  };

  const generateBlockingLayer = async () => {
    if (sceneSpec.scene.overarching_prompt.trim().length === 0) {
      setJobFeedback("Set an overarching scene prompt before generating a blocking layer.");
      return;
    }
    await submitGenerationJob("SKETCH", { allowSceneSketch: true });
  };

  /** Queue `count` object sketches for the selected object (cycle passes or variants). */
  const queueSketches = async (count: number, label: "cycle" | "variant") => {
    if (!selectedObject) {
      setJobFeedback(
        label === "cycle"
          ? "Select an object before cycling wireframe generation."
          : "Select an object before generating wireframe variants.",
      );
      return;
    }
    const noun = label === "cycle" ? "wireframe passes" : "wireframe variants";
    await runSubmission(
      "SKETCH",
      `Generating ${count} ${noun} for ${selectedObject.name}...`,
      label === "cycle" ? "Wireframe cycle failed" : "Variant generation failed",
      async () => {
        for (let index = 0; index < count; index += 1) {
          await queueGenerationJob("SKETCH", {
            targetObjectId: selectedObject.id,
            generationMode: "OBJECT",
          });
        }
        return label === "cycle"
          ? `Queued ${count} wireframe cycles for ${selectedObject.name}.`
          : `Queued ${count} wireframe variants for ${selectedObject.name}.`;
      },
    );
  };

  const generateWireframeCycle = (requested: number) =>
    queueSketches(Math.min(5, Math.max(2, requested)), "cycle");
  const generateWireframeVariants = (requested: number) =>
    queueSketches(Math.min(8, Math.max(1, requested)), "variant");

  const chooseWireframeCandidate = (artifactId: string) => {
    if (!selectedObject) {
      return;
    }
    executeCommand(setObjectPreferredWireframeCommand(selectedObject.id, artifactId));
    setJobFeedback(`Selected wireframe candidate ${artifactId} for ${selectedObject.name}.`);
  };

  const clearPreferredWireframeCandidate = () => {
    if (!selectedObject) {
      return;
    }
    executeCommand(setObjectPreferredWireframeCommand(selectedObject.id, null));
    setJobFeedback("Wireframe candidate reset to latest successful sketch.");
  };

  const queueOrderedRenderPipeline = async (includeRefine: boolean) => {
    if (renderOrderedObjects.length === 0) {
      setJobFeedback("No visible objects to render.");
      return;
    }
    if (derived.unanchoredRenderableObjects.length > 0) {
      setJobFeedback(
        `Anchor all objects before full render. Unanchored: ${derived.unanchoredRenderableObjects
          .map((object) => object.name)
          .join(", ")}`,
      );
      return;
    }
    const missingWireframeObjects = renderOrderedObjects.filter(
      (object) => !wireframeFor(object.id),
    );
    if (missingWireframeObjects.length > 0) {
      setJobFeedback(
        `Generate or choose wireframes before full render. Missing: ${missingWireframeObjects
          .map((object) => object.name)
          .join(", ")}`,
      );
      return;
    }
    await runSubmission(
      "OBJECT_RENDER",
      includeRefine
        ? "Queueing bottom-to-top object renders, composite, and refine..."
        : "Queueing bottom-to-top object renders, then composite...",
      "Layered render queue failed",
      async () => {
        // The composite waits for every render, and refine for the composite, so a
        // failed or slow render can never produce a composite with missing objects.
        const renderJobIds: string[] = [];
        for (const object of renderOrderedObjects) {
          const renderJob = await queueGenerationJob("OBJECT_RENDER", {
            targetObjectId: object.id,
            wireframeArtifactId: wireframeFor(object.id),
            generationMode: "OBJECT",
          });
          renderJobIds.push(renderJob.id);
        }
        const compositeJob = await queueGenerationJob("FINAL_COMPOSITE", undefined, renderJobIds);
        if (includeRefine) {
          await queueGenerationJob("REFINE", undefined, [compositeJob.id]);
        }
        return includeRefine
          ? `Queued ${renderOrderedObjects.length} object render job(s) + composite + refine.`
          : `Queued ${renderOrderedObjects.length} object render job(s) in layer order + final composite.`;
      },
    );
  };

  const retryFailedObjectRenders = async () => {
    const failedObjects = renderOrderedObjects.filter(
      (object) => derived.latestObjectRenderJobByObjectId.get(object.id)?.status === "FAILED",
    );
    if (failedObjects.length === 0) {
      setJobFeedback("No failed object renders to retry.");
      return;
    }
    await runSubmission(
      "OBJECT_RENDER",
      `Retrying ${failedObjects.length} failed object render(s)...`,
      "Retry failed",
      async () => {
        for (const object of failedObjects) {
          await queueGenerationJob("OBJECT_RENDER", {
            targetObjectId: object.id,
            wireframeArtifactId: wireframeFor(object.id),
            generationMode: "OBJECT",
          });
        }
        return `Queued ${failedObjects.length} object render retry job(s).`;
      },
    );
  };

  return {
    activeSubmission,
    jobFeedback,
    setJobFeedback,
    submitGenerationJob,
    generateBlockingLayer,
    generateWireframeCycle,
    generateWireframeVariants,
    chooseWireframeCandidate,
    clearPreferredWireframeCandidate,
    renderOrderedLayersAndComposite: () => queueOrderedRenderPipeline(false),
    renderOrderedLayersCompositeAndRefine: () => queueOrderedRenderPipeline(true),
    retryFailedObjectRenders,
  };
}

export type GenerationActions = ReturnType<typeof useGenerationActions>;
