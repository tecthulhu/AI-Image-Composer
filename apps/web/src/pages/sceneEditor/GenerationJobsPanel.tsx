import { useState } from "react";
import type { SceneObject } from "@ai-image-composer/shared";

import { jobFeedbackTone } from "./selectors";
import type { EditorDerivedState } from "./useEditorDerivedState";
import type { GenerationActions } from "./useGenerationActions";

interface GenerationJobsPanelProps {
  derived: EditorDerivedState;
  actions: GenerationActions;
  selectedObject: SceneObject | null;
  zoneCount: number;
  disabled: boolean;
  showFinalComposite: boolean;
  onToggleFinalComposite: () => void;
}

export function GenerationJobsPanel({
  derived,
  actions,
  selectedObject,
  zoneCount,
  disabled,
  showFinalComposite,
  onToggleFinalComposite,
}: GenerationJobsPanelProps) {
  const [wireframeCycleCount, setWireframeCycleCount] = useState(3);
  const [wireframeVariantCount, setWireframeVariantCount] = useState(4);
  const busy = actions.activeSubmission !== null || disabled;
  const { flowChecklist, renderProgress, renderOrderedObjects, finalCompositeArtifactId } = derived;
  const completed = flowChecklist.filter((item) => item.done).length;

  return (
    <section className="generation-tools">
      <h3>Generation Jobs</h3>
      <p>
        Blocking pass uses scene prompt. SKETCH/OBJECT_RENDER use selected object. OBJECT_RENDER
        jobs can be queued in full layer order for end-to-end composition.
      </p>
      <section className="flow-readiness">
        <h4>Release 0.5 Readiness</h4>
        <p className="flow-summary">
          {completed}/{flowChecklist.length} steps complete
        </p>
        <ul className="flow-checklist">
          {flowChecklist.map((item) => (
            <li key={item.id} className={`flow-check-item ${item.done ? "done" : "todo"}`}>
              <span className="flow-check-state">{item.done ? "Done" : "Pending"}</span>
              <span>{item.label}</span>
            </li>
          ))}
        </ul>
      </section>
      <div className="tool-row">
        <button
          type="button"
          className="button-link"
          onClick={() => void actions.generateBlockingLayer()}
          disabled={busy}
        >
          Generate Blocking Layer
        </button>
        <button
          type="button"
          className="button-link"
          onClick={() => void actions.submitGenerationJob("SKETCH")}
          disabled={busy || !selectedObject}
        >
          Generate Wireframe
        </button>
        <button
          type="button"
          className="button-link"
          onClick={() => void actions.submitGenerationJob("OBJECT_RENDER")}
          disabled={busy || !selectedObject}
        >
          Render Object
        </button>
        <button
          type="button"
          className="button-link"
          onClick={() => void actions.renderOrderedLayersAndComposite()}
          disabled={busy || renderOrderedObjects.length === 0}
        >
          Render All Layers + Composite
        </button>
        <button
          type="button"
          className="button-link"
          onClick={() => void actions.renderOrderedLayersCompositeAndRefine()}
          disabled={busy || renderOrderedObjects.length === 0}
        >
          Render Full Scene + Refine
        </button>
      </div>
      <div className="tool-row">
        <button
          type="button"
          className="button-link"
          onClick={() => void actions.submitGenerationJob("ZONE_RENDER")}
          disabled={busy || zoneCount === 0}
        >
          Generate Zones
        </button>
        <button
          type="button"
          className="button-link"
          onClick={() => void actions.submitGenerationJob("REFINE")}
          disabled={busy || !finalCompositeArtifactId}
        >
          Refine Composite
        </button>
        <button
          type="button"
          className="mini-button"
          onClick={() => void actions.submitGenerationJob("FINAL_COMPOSITE")}
          disabled={busy}
        >
          Composite Only
        </button>
      </div>
      <div className="tool-row">
        <label className="field-label" htmlFor="wireframe-cycle-count">
          Cycle Count (2-5)
        </label>
        <input
          id="wireframe-cycle-count"
          className="text-input"
          type="number"
          min={2}
          max={5}
          value={wireframeCycleCount}
          onChange={(event) => setWireframeCycleCount(Number(event.target.value))}
        />
        <button
          type="button"
          className="mini-button"
          onClick={() => void actions.generateWireframeCycle(wireframeCycleCount)}
          disabled={busy || !selectedObject}
        >
          Cycle Wireframe
        </button>
      </div>
      <div className="tool-row">
        <label className="field-label" htmlFor="wireframe-variant-count">
          Variant Count
        </label>
        <input
          id="wireframe-variant-count"
          className="text-input"
          type="number"
          min={1}
          max={8}
          value={wireframeVariantCount}
          onChange={(event) => setWireframeVariantCount(Number(event.target.value))}
        />
        <button
          type="button"
          className="mini-button"
          onClick={() => void actions.generateWireframeVariants(wireframeVariantCount)}
          disabled={busy || !selectedObject}
        >
          Generate N Variants
        </button>
        <button
          type="button"
          className="mini-button"
          onClick={actions.clearPreferredWireframeCandidate}
          disabled={
            !selectedObject ||
            !derived.preferredWireframeArtifactsByObjectId[selectedObject.id] ||
            disabled
          }
        >
          Use Latest
        </button>
      </div>
      {selectedObject ? (
        <WireframeCandidates
          objectName={selectedObject.name}
          candidates={derived.selectedObjectSketchCandidates}
          onChoose={actions.chooseWireframeCandidate}
        />
      ) : null}
      <section className="scene-versions-panel">
        <h4>Layer Render Progress</h4>
        <p>
          {renderProgress.succeeded}/{renderProgress.total} succeeded ·
          {` queued ${renderProgress.queued} · running ${renderProgress.running} · failed ${renderProgress.failed} · pending ${renderProgress.missing}`}
        </p>
        <div className="tool-row">
          <button
            type="button"
            className="mini-button"
            onClick={() => void actions.retryFailedObjectRenders()}
            disabled={busy || renderProgress.failed === 0}
          >
            Retry Failed Object Renders
          </button>
        </div>
      </section>
      <div className="tool-row">
        <button
          type="button"
          className="mini-button"
          onClick={onToggleFinalComposite}
          disabled={!finalCompositeArtifactId || disabled}
        >
          {showFinalComposite ? "Hide Composite Layer" : "Show Composite Layer"}
        </button>
      </div>
      <p className={`generation-status status-${jobFeedbackTone(actions.jobFeedback)}`}>
        {actions.jobFeedback}
      </p>
      <p className="generation-status">
        Latest blocking pass: {derived.blockingArtifactId ?? "none"}
      </p>
      <p className="generation-status">Latest composite: {finalCompositeArtifactId ?? "none"}</p>
    </section>
  );
}

function WireframeCandidates({
  objectName,
  candidates,
  onChoose,
}: {
  objectName: string;
  candidates: string[];
  onChoose: (artifactId: string) => void;
}) {
  return (
    <div className="artifact-gallery-panel">
      <h4>Wireframe Candidates ({objectName})</h4>
      {candidates.length === 0 ? (
        <p className="job-empty">No sketch candidates yet.</p>
      ) : (
        <ul className="artifact-gallery-list">
          {candidates.map((artifactId) => (
            <li key={`candidate_${artifactId}`} className="artifact-gallery-item">
              <a
                href={`/api/artifacts/${artifactId}`}
                target="_blank"
                rel="noreferrer"
                className="artifact-gallery-thumb-link"
              >
                <img
                  src={`/api/artifacts/${artifactId}`}
                  alt={`Wireframe candidate ${artifactId}`}
                  className="artifact-gallery-thumb"
                  loading="lazy"
                />
              </a>
              <div className="artifact-gallery-meta">
                <p className="artifact-gallery-title">{artifactId}</p>
                <button type="button" className="mini-button" onClick={() => onChoose(artifactId)}>
                  Use Candidate
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
