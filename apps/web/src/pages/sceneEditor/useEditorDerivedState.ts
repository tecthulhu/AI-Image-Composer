import { useMemo } from "react";
import type { SceneSpec } from "@ai-image-composer/shared";

import type { JobRead } from "../../api/jobs";
import {
  mapLatestBlockingSketchArtifactId,
  mapLatestFinalCompositeArtifactId,
  mapLatestObjectRenderArtifactsByObjectId,
  mapLatestSketchArtifactsByObjectId,
  mapRecentSuccessfulArtifacts,
  mapSketchArtifactCandidatesByObjectId,
} from "../../state/jobArtifacts";
import {
  flowChecklist,
  latestObjectRenderJobs,
  preferredWireframes,
  renderOrderedObjects,
  renderProgress,
} from "./selectors";

/** Everything the editor derives from the scene spec and the scene's jobs. */
export function useEditorDerivedState(
  sceneSpec: SceneSpec,
  sceneJobs: JobRead[],
  selectedObjectId: string | null,
) {
  const objectLayer = useMemo(
    () => sceneSpec.layers.find((layer) => layer.type === "OBJECT"),
    [sceneSpec.layers],
  );
  const selectedObject = useMemo(
    () => sceneSpec.objects.find((object) => object.id === selectedObjectId) ?? null,
    [sceneSpec.objects, selectedObjectId],
  );
  const preferredWireframeArtifactsByObjectId = useMemo(
    () => preferredWireframes(sceneSpec.objects),
    [sceneSpec.objects],
  );
  const wireframeArtifactsByObjectId = useMemo(
    () => ({
      ...mapLatestSketchArtifactsByObjectId(sceneJobs),
      ...preferredWireframeArtifactsByObjectId,
    }),
    [sceneJobs, preferredWireframeArtifactsByObjectId],
  );
  const sketchCandidatesByObjectId = useMemo(
    () => mapSketchArtifactCandidatesByObjectId(sceneJobs, 8),
    [sceneJobs],
  );
  const selectedObjectSketchCandidates = useMemo(
    () => (selectedObjectId ? (sketchCandidatesByObjectId[selectedObjectId] ?? []) : []),
    [selectedObjectId, sketchCandidatesByObjectId],
  );
  const objectRenderArtifactsByObjectId = useMemo(
    () => mapLatestObjectRenderArtifactsByObjectId(sceneJobs),
    [sceneJobs],
  );
  const blockingArtifactId = useMemo(
    () => mapLatestBlockingSketchArtifactId(sceneJobs),
    [sceneJobs],
  );
  const finalCompositeArtifactId = useMemo(
    () => mapLatestFinalCompositeArtifactId(sceneJobs),
    [sceneJobs],
  );
  const recentArtifacts = useMemo(() => mapRecentSuccessfulArtifacts(sceneJobs, 10), [sceneJobs]);
  const orderedObjects = useMemo(() => renderOrderedObjects(sceneSpec), [sceneSpec]);
  const unanchoredRenderableObjects = useMemo(
    () => orderedObjects.filter((object) => object.metadata?.anchored !== true),
    [orderedObjects],
  );
  const latestObjectRenderJobByObjectId = useMemo(
    () => latestObjectRenderJobs(sceneJobs),
    [sceneJobs],
  );
  const progress = useMemo(
    () => renderProgress(orderedObjects, latestObjectRenderJobByObjectId),
    [latestObjectRenderJobByObjectId, orderedObjects],
  );
  const checklist = useMemo(
    () =>
      flowChecklist({
        overarchingPrompt: sceneSpec.scene.overarching_prompt,
        blockingArtifactId,
        stagedObjectCount: orderedObjects.length,
        objectsWithWireframeCount: orderedObjects.filter(
          (object) =>
            Boolean(preferredWireframeArtifactsByObjectId[object.id]) ||
            Boolean(wireframeArtifactsByObjectId[object.id]),
        ).length,
        anchoredObjectCount: orderedObjects.filter((object) => object.metadata?.anchored === true)
          .length,
        finalCompositeArtifactId,
      }),
    [
      blockingArtifactId,
      finalCompositeArtifactId,
      orderedObjects,
      preferredWireframeArtifactsByObjectId,
      sceneSpec.scene.overarching_prompt,
      wireframeArtifactsByObjectId,
    ],
  );

  /** The wireframe a render should use for an object: the picked one, else the latest. */
  const wireframeFor = (objectId: string): string | undefined =>
    preferredWireframeArtifactsByObjectId[objectId] ?? wireframeArtifactsByObjectId[objectId];

  return {
    objectLayer,
    selectedObject,
    preferredWireframeArtifactsByObjectId,
    wireframeArtifactsByObjectId,
    selectedObjectSketchCandidates,
    objectRenderArtifactsByObjectId,
    blockingArtifactId,
    finalCompositeArtifactId,
    recentArtifacts,
    renderOrderedObjects: orderedObjects,
    unanchoredRenderableObjects,
    latestObjectRenderJobByObjectId,
    renderProgress: progress,
    flowChecklist: checklist,
    wireframeFor,
  };
}

export type EditorDerivedState = ReturnType<typeof useEditorDerivedState>;
