import type { EditorDerivedState } from "./useEditorDerivedState";

type RecentArtifact = EditorDerivedState["recentArtifacts"][number];

function caption(artifact: RecentArtifact) {
  const target = artifact.targetObjectId ? ` · ${artifact.targetObjectId}` : "";
  return `${artifact.jobType}${target}`;
}

export function RecentArtifactsPanel({ artifacts }: { artifacts: RecentArtifact[] }) {
  return (
    <section className="artifact-gallery-panel">
      <h3>Recent Artifacts</h3>
      {artifacts.length === 0 ? (
        <p className="job-empty">No successful artifact outputs yet.</p>
      ) : (
        <ul className="artifact-gallery-list">
          {artifacts.map((artifact) => (
            <li key={`${artifact.jobId}:${artifact.artifactId}`} className="artifact-gallery-item">
              <a
                href={`/api/artifacts/${artifact.artifactId}`}
                target="_blank"
                rel="noreferrer"
                className="artifact-gallery-thumb-link"
              >
                <img
                  src={`/api/artifacts/${artifact.artifactId}`}
                  alt={`Artifact ${artifact.artifactId}`}
                  className="artifact-gallery-thumb"
                  loading="lazy"
                />
              </a>
              <div className="artifact-gallery-meta">
                <p className="artifact-gallery-title">{caption(artifact)}</p>
                <p className="artifact-gallery-subtitle">
                  {artifact.createdAt
                    ? new Date(artifact.createdAt).toLocaleTimeString()
                    : "time unknown"}
                </p>
                <a
                  href={`/api/artifacts/${artifact.artifactId}`}
                  target="_blank"
                  rel="noreferrer"
                  className="mini-button"
                >
                  Open Artifact
                </a>
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
