export const OBJECT_PRESETS = [
  {
    id: "person",
    label: "Person",
    name: "Person",
    kind: "person",
    prompt: "A person standing naturally, facing camera, clean silhouette",
    width: 140,
    height: 260,
  },
  {
    id: "table",
    label: "Table",
    name: "Table",
    kind: "prop",
    prompt: "A wooden table, three-quarter view, clean silhouette",
    width: 220,
    height: 140,
  },
  {
    id: "birthday_cake",
    label: "Birthday Cake",
    name: "Birthday Cake",
    kind: "prop",
    prompt: "A birthday cake with candles, clean silhouette",
    width: 120,
    height: 120,
  },
] as const;

export type ObjectPreset = (typeof OBJECT_PRESETS)[number];

export const PALETTE_PRESETS = [
  { value: "balanced_warm", label: "Balanced Warm" },
  { value: "vibrant_pop", label: "Vibrant Pop" },
  { value: "muted_cinematic", label: "Muted Cinematic" },
  { value: "pastel_soft", label: "Pastel Soft" },
  { value: "nocturne_cool", label: "Nocturne Cool" },
] as const;

export const LIGHTING_PROFILES = [
  { value: "soft_indoor", label: "Soft Indoor" },
  { value: "golden_hour", label: "Golden Hour" },
  { value: "studio_even", label: "Studio Even" },
  { value: "night_neon", label: "Night Neon" },
] as const;
