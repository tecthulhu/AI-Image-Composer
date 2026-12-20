import { useCallback, useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";

import type { JobRead } from "../api/jobs";
import { JobStatusPanel } from "../components/JobStatusPanel";
import { LayersPanel } from "../components/LayersPanel";
import {
  ObjectPromptEditor,
  type ObjectPromptEditorValues,
} from "../components/ObjectPromptEditor";
import {
  type OverarchingPromptEditorValues,
  OverarchingPromptEditor,
} from "../components/OverarchingPromptEditor";
import { RelationsEditor } from "../components/RelationsEditor";
import { SceneCanvas } from "../components/SceneCanvas";
import { ZoneEditor } from "../components/ZoneEditor";
import { ROUTES } from "../routes";
import {
  moveObjectCommand,
  setNegativePromptCommand,
  setObjectNegativePromptCommand,
  setObjectPromptCommand,
  setOverarchingPromptCommand,
  setStylePresetCommand,
} from "../state/commands";
import { SceneStoreProvider, useSceneStore } from "../state/sceneStore";
import { GenerationJobsPanel } from "./sceneEditor/GenerationJobsPanel";
import { GenerationSettingsPanel } from "./sceneEditor/GenerationSettingsPanel";
import { ObjectToolsPanel } from "./sceneEditor/ObjectToolsPanel";
import { RecentArtifactsPanel } from "./sceneEditor/RecentArtifactsPanel";
import { SceneVersionsPanel } from "./sceneEditor/SceneVersionsPanel";
import { persistTone, sceneLoadTone } from "./sceneEditor/selectors";
import { useEditorDerivedState } from "./sceneEditor/useEditorDerivedState";
import { useEditorShortcuts } from "./sceneEditor/useEditorShortcuts";
import { useGenerationActions } from "./sceneEditor/useGenerationActions";
import { useObjectActions } from "./sceneEditor/useObjectActions";
import { useRelationValidation } from "./sceneEditor/useRelationValidation";
import { useScenePersistence } from "./sceneEditor/useScenePersistence";
import { useZoneDrawing } from "./sceneEditor/useZoneDrawing";

/**
 * The scene editor: owns selection and the job list, and wires the editor's hooks
 * (persistence, derived state, actions, shortcuts) to its panels.
 */
function SceneEditorShell({ sceneId }: { sceneId: string }) {
  const [selectedObjectId, setSelectedObjectId] = useState<string | null>(null);
  const [sceneJobs, setSceneJobs] = useState<JobRead[]>([]);
  const [showFinalComposite, setShowFinalComposite] = useState(true);

  const { sceneSpec, commandLog, canUndo, canRedo, executeCommand, undo, redo, loadSceneSpec } =
    useSceneStore();
  const persistence = useScenePersistence(sceneId, sceneSpec, loadSceneSpec);
  const controlsDisabled = persistence.isLoadingScene || !persistence.isHydratedFromApi;
  const derived = useEditorDerivedState(sceneSpec, sceneJobs, selectedObjectId);
  const { selectedObject } = derived;
  const relations = useRelationValidation(sceneId, sceneSpec, !controlsDisabled);
  const zones = useZoneDrawing(sceneSpec, executeCommand);
  const generation = useGenerationActions({
    sceneSpec,
    selectedObject,
    derived,
    executeCommand,
    persistNow: persistence.persistNow,
    setPersistMessage: persistence.setPersistMessage,
  });
  const objectActions = useObjectActions({
    sceneSpec,
    objectLayer: derived.objectLayer,
    selectedObject,
    executeCommand,
    setSelectedObjectId,
    setJobFeedback: generation.setJobFeedback,
  });

  // Drop the selection when the selected object disappears (deleted, undone, restored).
  useEffect(() => {
    if (selectedObjectId && !sceneSpec.objects.some((object) => object.id === selectedObjectId)) {
      setSelectedObjectId(null);
    }
  }, [sceneSpec.objects, selectedObjectId]);

  const clearSelection = useCallback(() => setSelectedObjectId(null), []);
  useEditorShortcuts({
    disabled: controlsDisabled,
    selectedObject,
    executeCommand,
    undo,
    redo,
    onObjectRemoved: clearSelection,
    onEscape: zones.cancelZoneDrawing,
  });

  const applyScenePrompt = (values: OverarchingPromptEditorValues) => {
    if (values.overarchingPrompt !== sceneSpec.scene.overarching_prompt) {
      executeCommand(setOverarchingPromptCommand(values.overarchingPrompt));
    }
    if (values.negativePrompt !== (sceneSpec.scene.negative_prompt ?? "")) {
      executeCommand(setNegativePromptCommand(values.negativePrompt));
    }
    if (values.stylePreset !== (sceneSpec.scene.style_preset ?? "default")) {
      executeCommand(setStylePresetCommand(values.stylePreset));
    }
  };

  const applyObjectPrompt = (values: ObjectPromptEditorValues) => {
    // Apply to the object the draft was written for, which may no longer be selected.
    const target = sceneSpec.objects.find((object) => object.id === values.objectId);
    if (!target) {
      return;
    }
    if (values.prompt !== target.prompt) {
      executeCommand(setObjectPromptCommand(target.id, values.prompt));
    }
    if (values.negativePrompt !== (target.negative_prompt ?? "")) {
      executeCommand(setObjectNegativePromptCommand(target.id, values.negativePrompt));
    }
  };

  return (
    <main className="editor-wrap">
      <header className="editor-header">
        <div>
          <h1>Scene Editor</h1>
          <p>Scene: {sceneId || "unknown"}</p>
          <p className={`generation-status status-${sceneLoadTone(persistence.sceneLoadMessage)}`}>
            {persistence.sceneLoadMessage}
          </p>
        </div>
        <div className="toolbar-cluster">
          <button type="button" className="button-link" onClick={undo} disabled={!canUndo}>
            Undo
          </button>
          <button type="button" className="button-link" onClick={redo} disabled={!canRedo}>
            Redo
          </button>
          <button
            type="button"
            className="button-link"
            onClick={() => void persistence.saveScene()}
            disabled={persistence.isPersistingScene || controlsDisabled}
          >
            Save Scene
          </button>
          <button
            type="button"
            className="button-link"
            onClick={() => void persistence.saveVersion()}
            disabled={persistence.isSavingVersion || controlsDisabled}
          >
            Save Version
          </button>
          <Link to={ROUTES.projects} className="button-link">
            Projects
          </Link>
        </div>
      </header>

      <section className="editor-grid">
        <LayersPanel sceneSpec={sceneSpec} executeCommand={executeCommand} />

        <SceneCanvas
          sceneSpec={sceneSpec}
          selectedObjectId={selectedObjectId}
          blockingArtifactId={derived.blockingArtifactId}
          wireframeArtifactsByObjectId={derived.wireframeArtifactsByObjectId}
          objectRenderArtifactsByObjectId={derived.objectRenderArtifactsByObjectId}
          finalCompositeArtifactId={showFinalComposite ? derived.finalCompositeArtifactId : null}
          zoneDrawingMode={zones.zoneDrawingMode}
          pendingLassoPoints={zones.pendingLassoPoints}
          onCreateRectZone={zones.createRectZone}
          onAddLassoPoint={zones.appendLassoPoint}
          onMoveObject={(objectId, deltaX, deltaY) =>
            executeCommand(moveObjectCommand(objectId, deltaX, deltaY))
          }
          onSelectObject={setSelectedObjectId}
        />

        <aside className="panel panel-right">
          <h2>Right Panel</h2>
          <p>Prompt, constraints, generation, and version history</p>
          <p className={`generation-status status-${persistTone(persistence.persistMessage)}`}>
            {persistence.persistMessage}
          </p>
          <OverarchingPromptEditor scene={sceneSpec.scene} onApply={applyScenePrompt} />
          <ObjectToolsPanel
            selectedObject={selectedObject}
            canAddObjects={Boolean(derived.objectLayer)}
            disabled={controlsDisabled}
            actions={objectActions}
          />
          <ObjectPromptEditor selectedObject={selectedObject} onApply={applyObjectPrompt} />
          <RelationsEditor
            sceneSpec={sceneSpec}
            executeCommand={executeCommand}
            conflicts={relations.relationConflicts}
            conflictMessage={relations.relationConflictMessage}
          />
          <ZoneEditor
            sceneSpec={sceneSpec}
            executeCommand={executeCommand}
            drawingMode={zones.zoneDrawingMode}
            pendingZoneName={zones.pendingZoneName}
            pendingLassoPoints={zones.pendingLassoPoints}
            onZoneNameChange={zones.setPendingZoneName}
            onStartRect={zones.beginRectZoneDrawing}
            onStartLasso={zones.beginLassoZoneDrawing}
            onFinishLasso={zones.finishLassoZone}
            onCancelDrawing={zones.cancelZoneDrawing}
          />
          <GenerationSettingsPanel
            defaults={sceneSpec.settings.defaults}
            executeCommand={executeCommand}
          />
          <GenerationJobsPanel
            derived={derived}
            actions={generation}
            selectedObject={selectedObject}
            zoneCount={sceneSpec.zones.length}
            disabled={controlsDisabled}
            showFinalComposite={showFinalComposite}
            onToggleFinalComposite={() => setShowFinalComposite((current) => !current)}
          />
          <SceneVersionsPanel
            versions={persistence.sceneVersions}
            message={persistence.sceneVersionMessage}
            onRestore={(versionNumber) => void persistence.restoreVersion(versionNumber)}
          />
          <RecentArtifactsPanel artifacts={derived.recentArtifacts} />
          <JobStatusPanel sceneId={sceneSpec.scene.id} onJobsUpdate={setSceneJobs} />
          <ul className="history-list">
            {commandLog
              .slice(-6)
              .reverse()
              .map((entry, index) => (
                <li key={`${entry}-${index}`}>{entry}</li>
              ))}
          </ul>
        </aside>
      </section>
    </main>
  );
}

export function SceneEditorPage() {
  const { sceneId = "" } = useParams();
  const resolvedSceneId = sceneId || "scene_unknown";

  return (
    <SceneStoreProvider key={resolvedSceneId} sceneId={resolvedSceneId}>
      <SceneEditorShell sceneId={resolvedSceneId} />
    </SceneStoreProvider>
  );
}
