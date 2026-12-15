/**
 * API request/response types, generated from the FastAPI/Pydantic models
 * (src/generated/api.ts). Regenerate with `pnpm gen:api`.
 */
import type { components } from "./generated/api";

type Schemas = components["schemas"];

export type ProjectCreate = Schemas["ProjectCreate"];
export type ProjectRead = Schemas["ProjectRead"];
export type SceneCreate = Schemas["SceneCreate"];
export type SceneRead = Schemas["SceneRead"];
export type SceneVersionRead = Schemas["SceneVersionRead"];
export type SceneVersionCreateResponse = Schemas["SceneVersionCreateResponse"];
export type JobCreate = Schemas["JobCreate"];
export type JobRead = Schemas["JobRead"];
export type RelationConflictRead = Schemas["RelationConflictRead"];
export type ArtifactRecord = Schemas["ArtifactRecord"];

export type { components, operations, paths } from "./generated/api";
