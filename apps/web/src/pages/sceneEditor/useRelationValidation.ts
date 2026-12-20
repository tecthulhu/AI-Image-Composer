import { useEffect, useMemo, useRef, useState } from "react";
import type { SceneSpec } from "@ai-image-composer/shared";

import { detectRelationConflicts, type RelationConflictRead } from "../../api/scenes";

/** Debounced server-side relation conflict check whenever relations or objects change. */
export function useRelationValidation(sceneId: string, sceneSpec: SceneSpec, enabled: boolean) {
  const [relationConflicts, setRelationConflicts] = useState<RelationConflictRead[]>([]);
  const [relationConflictMessage, setRelationConflictMessage] = useState(
    "Relation validation is idle.",
  );
  const latestSceneSpecRef = useRef<SceneSpec | null>(null);

  useEffect(() => {
    latestSceneSpecRef.current = sceneSpec;
  }, [sceneSpec]);

  const relationSignature = useMemo(
    () =>
      sceneSpec.relations
        .map(
          (relation) =>
            `${relation.id}:${relation.subject_object_id}:${relation.predicate}:${relation.object_object_id}`,
        )
        .join("|"),
    [sceneSpec.relations],
  );
  const objectSignature = useMemo(
    () => sceneSpec.objects.map((object) => `${object.id}:${object.name}`).join("|"),
    [sceneSpec.objects],
  );

  useEffect(() => {
    if (!enabled) {
      return;
    }

    let isActive = true;
    const timer = window.setTimeout(async () => {
      setRelationConflictMessage("Validating directional relations...");
      try {
        const sceneSpecSnapshot = latestSceneSpecRef.current;
        if (!sceneSpecSnapshot) {
          return;
        }
        const conflicts = await detectRelationConflicts(sceneId, sceneSpecSnapshot);
        if (!isActive) {
          return;
        }
        setRelationConflicts(conflicts);
        setRelationConflictMessage(
          conflicts.length === 0
            ? "No directional conflicts detected."
            : `${conflicts.length} conflict${conflicts.length === 1 ? "" : "s"} detected.`,
        );
      } catch (error) {
        if (!isActive) {
          return;
        }
        const message =
          error instanceof Error ? error.message : "Failed to validate relation constraints";
        setRelationConflictMessage(`Conflict validation unavailable: ${message}`);
      }
    }, 300);

    return () => {
      isActive = false;
      window.clearTimeout(timer);
    };
  }, [enabled, relationSignature, objectSignature, sceneId]);

  return { relationConflicts, relationConflictMessage };
}
