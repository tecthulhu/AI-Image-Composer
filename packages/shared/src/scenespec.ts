/**
 * SceneSpec types for the web app. They are aliases of types generated from the API's
 * Pydantic models (src/generated/api.ts), so the TypeScript and Python contracts can't
 * drift: change apps/api/models/scenespec.py, then run `pnpm gen:api`.
 */
import type { components } from "./generated/api";

type Schemas = components["schemas"];

export const SCENE_SPEC_SCHEMA_VERSION = "0.1.0";

/** A SceneSpec as the API returns it: every defaulted field is present. */
export type SceneSpec = Schemas["SceneSpec-Output"];
/** A SceneSpec as the API accepts it: defaulted fields may be omitted. */
export type SceneSpecInput = Schemas["SceneSpec-Input"];

export type JobType = Schemas["JobType"];
export type JobStatus = Schemas["JobStatus"];
export type RelationPredicate = Schemas["Predicate"];
export type LayerType = Schemas["LayerType"];
export type ArtifactType = Schemas["ArtifactType"];

export type SceneLayer = SceneSpec["layers"][number];
export type SceneObject = SceneSpec["objects"][number];
export type SceneRelation = SceneSpec["relations"][number];
export type SceneZone = SceneSpec["zones"][number];

export function createEmptySceneSpec(sceneId: string, title: string): SceneSpec {
  return {
    schema_version: SCENE_SPEC_SCHEMA_VERSION,
    scene: {
      id: sceneId,
      title,
      overarching_prompt: "",
      negative_prompt: "",
      style_preset: "default",
      created_at: null,
      updated_at: null,
    },
    layers: [],
    objects: [],
    relations: [],
    artifacts: [],
    jobs: [],
    zones: [],
    constraints: [],
    settings: {
      units: "px",
      canvas: {
        width: 820,
        height: 520,
        background_color: "transparent",
      },
      defaults: {
        seed_policy: "per_job",
        sampler: "default",
        steps: 30,
        cfg_scale: 7,
        refine_strength: 0.25,
        palette_preset: "balanced_warm",
        lighting_profile: "soft_indoor",
        harmonization_strength: 0.6,
      },
      models: {
        sketch_adapter: "fake_sketch_v1",
        object_render_adapter: "fake_object_v1",
        composite_adapter: "simple_alpha_v1",
        zone_adapter: "simple_zone_v1",
      },
    },
    history: {
      scene_version: 0,
      notes: "",
    },
  };
}
