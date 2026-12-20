import type { SceneVersionRead } from "../../api/scenes";

interface SceneVersionsPanelProps {
  versions: SceneVersionRead[];
  message: string;
  onRestore: (versionNumber: number) => void;
}

export function SceneVersionsPanel({ versions, message, onRestore }: SceneVersionsPanelProps) {
  return (
    <section className="scene-versions-panel">
      <h3>Scene Versions</h3>
      <p>{message}</p>
      {versions.length === 0 ? (
        <p className="job-empty">No save points yet.</p>
      ) : (
        <ul className="version-list">
          {versions.map((version) => (
            <li key={version.id} className="version-item">
              <span>
                v{version.version_number}{" "}
                {version.created_at ? `(${new Date(version.created_at).toLocaleString()})` : ""}
              </span>
              <button
                type="button"
                className="mini-button"
                onClick={() => onRestore(version.version_number)}
              >
                Restore
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
