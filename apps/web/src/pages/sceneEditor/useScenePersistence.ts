import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { SceneSpec } from "@ai-image-composer/shared";

import {
  createSceneVersion,
  getSceneSpec,
  getSceneVersion,
  listSceneVersions,
  upsertSceneSpec,
  upsertSceneSpecOnUnload,
  type SceneVersionRead,
} from "../../api/scenes";
import { createSaveQueue } from "../../state/saveQueue";

/**
 * Loading the scene, serialized autosave (see state/saveQueue.ts), saving on
 * leave/unload, and explicit versions.
 */
export function useScenePersistence(
  sceneId: string,
  sceneSpec: SceneSpec,
  loadSceneSpec: (spec: SceneSpec) => void,
) {
  const [sceneLoadMessage, setSceneLoadMessage] = useState("Loading scene...");
  const [sceneVersionMessage, setSceneVersionMessage] = useState("No manual versions saved yet.");
  const [persistMessage, setPersistMessage] = useState("Scene persistence idle.");
  const [sceneVersions, setSceneVersions] = useState<SceneVersionRead[]>([]);
  const [isHydratedFromApi, setIsHydratedFromApi] = useState(false);
  const [isLoadingScene, setIsLoadingScene] = useState(true);
  const [isPersistingScene, setIsPersistingScene] = useState(false);
  const [isSavingVersion, setIsSavingVersion] = useState(false);
  const autosaveSkipRef = useRef(true);

  // One serialized save queue per scene.
  const saveQueue = useMemo(
    () =>
      createSaveQueue<SceneSpec>({
        save: (spec) => upsertSceneSpec(sceneId, spec),
        saveOnUnload: (spec) => upsertSceneSpecOnUnload(sceneId, spec),
        onStatus: (status) => {
          if (status.kind === "saving") {
            setPersistMessage("Auto-saving scene spec...");
          } else if (status.kind === "saved") {
            setPersistMessage(`Auto-saved at ${status.at.toLocaleTimeString()}.`);
          } else if (status.kind === "error") {
            setPersistMessage(`Auto-save failed: ${status.message}`);
          }
        },
      }),
    [sceneId],
  );

  const refreshSceneVersions = useCallback(async () => {
    try {
      const versions = await listSceneVersions(sceneId);
      setSceneVersions(versions);
      if (versions.length === 0) {
        setSceneVersionMessage("No saved versions yet.");
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : "Failed to fetch versions";
      setSceneVersionMessage(`Version list unavailable: ${message}`);
    }
  }, [sceneId]);

  useEffect(() => {
    let isActive = true;

    const hydrateFromApi = async () => {
      setIsLoadingScene(true);
      setSceneLoadMessage("Loading scene from API...");
      try {
        const loaded = await getSceneSpec(sceneId);
        if (!isActive) {
          return;
        }
        loadSceneSpec(loaded);
        setIsHydratedFromApi(true);
        setSceneLoadMessage("Scene loaded from API.");
      } catch (error) {
        if (!isActive) {
          return;
        }
        const message = error instanceof Error ? error.message : "Failed to load scene spec";
        setSceneLoadMessage(`Using local scene seed: ${message}`);
        setIsHydratedFromApi(false);
      } finally {
        if (isActive) {
          setIsLoadingScene(false);
        }
      }

      await refreshSceneVersions();
    };

    void hydrateFromApi();
    return () => {
      isActive = false;
    };
  }, [loadSceneSpec, refreshSceneVersions, sceneId]);

  useEffect(() => {
    if (!isHydratedFromApi || isLoadingScene) {
      return;
    }
    if (autosaveSkipRef.current) {
      autosaveSkipRef.current = false;
      return;
    }
    saveQueue.schedule(sceneSpec);
  }, [saveQueue, sceneSpec, isHydratedFromApi, isLoadingScene]);

  // Leaving the editor (route change/unmount): save what's pending. Closing the tab or
  // reloading: hand the pending spec to a keepalive request, or ask the browser to
  // confirm leaving if it cannot be sent.
  useEffect(() => {
    const onBeforeUnload = (event: BeforeUnloadEvent) => {
      if (!saveQueue.flushOnUnload()) {
        event.preventDefault();
      }
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => {
      window.removeEventListener("beforeunload", onBeforeUnload);
      void saveQueue.flush().catch(() => undefined);
      saveQueue.dispose();
    };
  }, [saveQueue]);

  /** Persist `spec` now, after any save already in flight; resolves once it is stored. */
  const persistNow = useCallback(
    async (spec: SceneSpec) => {
      saveQueue.schedule(spec);
      await saveQueue.flush();
    },
    [saveQueue],
  );

  const saveScene = useCallback(async () => {
    setIsPersistingScene(true);
    try {
      await persistNow(sceneSpec);
      setPersistMessage(`Scene saved at ${new Date().toLocaleTimeString()}.`);
    } catch (error) {
      const message = error instanceof Error ? error.message : "Failed to save scene";
      setPersistMessage(`Save failed: ${message}`);
    } finally {
      setIsPersistingScene(false);
    }
  }, [persistNow, sceneSpec]);

  const saveVersion = useCallback(async () => {
    setIsSavingVersion(true);
    try {
      // Drain pending autosaves first so none lands after (and over) the snapshot.
      await saveQueue.flush().catch(() => undefined);
      const result = await createSceneVersion(sceneId, sceneSpec);
      setSceneVersionMessage(`Saved version ${result.version.version_number}.`);
      await refreshSceneVersions();
    } catch (error) {
      const message = error instanceof Error ? error.message : "Failed to save version";
      setSceneVersionMessage(`Save version failed: ${message}`);
    } finally {
      setIsSavingVersion(false);
    }
  }, [refreshSceneVersions, saveQueue, sceneId, sceneSpec]);

  const restoreVersion = useCallback(
    async (versionNumber: number) => {
      try {
        const restored = await getSceneVersion(sceneId, versionNumber);
        loadSceneSpec(restored);
        setSceneVersionMessage(`Restored version ${versionNumber}.`);
        setPersistMessage("Version restored. Save or keep editing.");
      } catch (error) {
        const message = error instanceof Error ? error.message : "Failed to restore version";
        setSceneVersionMessage(`Restore failed: ${message}`);
      }
    },
    [loadSceneSpec, sceneId],
  );

  return {
    sceneLoadMessage,
    persistMessage,
    setPersistMessage,
    sceneVersions,
    sceneVersionMessage,
    isHydratedFromApi,
    isLoadingScene,
    isPersistingScene,
    isSavingVersion,
    persistNow,
    saveScene,
    saveVersion,
    restoreVersion,
  };
}
