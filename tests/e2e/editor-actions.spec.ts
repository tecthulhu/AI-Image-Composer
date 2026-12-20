import { expect, test, type Page } from "@playwright/test";

import { createEmptySceneSpec, type SceneSpec } from "../../packages/shared/src/scenespec";

/**
 * Editor panels wired to real requests: object tools, generation jobs, versions.
 * The API is mocked; assertions are on what the editor actually sends.
 */

const SCENE_ID = "scene_actions";

function sceneFixture(): SceneSpec {
  const spec = createEmptySceneSpec(SCENE_ID, "Actions Scene");
  spec.scene.overarching_prompt = "a birthday party";
  spec.layers = [
    {
      id: "layer_obj",
      type: "OBJECT",
      name: "Objects",
      order: 1,
      visible: true,
      locked: false,
      metadata: {},
    },
  ];
  spec.objects = [
    {
      id: "obj_cake",
      layer_id: "layer_obj",
      name: "Cake",
      kind: "prop",
      prompt: "a cake",
      negative_prompt: "",
      transform: {
        x: 100,
        y: 100,
        scale_x: 1,
        scale_y: 1,
        rotation_deg: 0,
        z_index: 0,
        anchor: "top_left",
        width: 120,
        height: 120,
      },
      wireframe: null,
      render: null,
      status: "DRAFT",
      metadata: {},
    },
  ];
  return spec;
}

interface Captured {
  jobs: Array<Record<string, unknown>>;
  specs: SceneSpec[];
  versions: number;
}

const FINISHED_CAKE_SKETCH = {
  id: "job_sketch",
  scene_id: SCENE_ID,
  job_type: "SKETCH",
  status: "SUCCEEDED",
  priority: 0,
  input: { target_object_id: "obj_cake" },
  output_artifact_ids: ["art_cake_wire"],
  logs: [],
  input_hash: null,
  error: null,
  started_at: null,
  finished_at: null,
  created_at: "2026-12-20T00:00:00Z",
  attempts: 1,
  max_attempts: 3,
  available_at: null,
  depends_on_job_ids: [],
};

async function mockApi(page: Page, { sketchDone = false } = {}): Promise<Captured> {
  const captured: Captured = { jobs: [], specs: [], versions: 0 };
  let spec = sceneFixture();
  await page.route(
    (url) => url.pathname.startsWith("/api/"),
    async (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname.replace(/^\/api/, "");
      const method = request.method();
      const json = (body: unknown) => route.fulfill({ json: body });
      if (path === `/scenes/${SCENE_ID}/spec` && method === "PUT") {
        spec = request.postDataJSON() as SceneSpec;
        captured.specs.push(spec);
        return json(spec);
      }
      if (path === `/scenes/${SCENE_ID}/spec`) {
        return json(spec);
      }
      if (path === "/jobs" && method === "POST") {
        const body = request.postDataJSON() as Record<string, unknown>;
        captured.jobs.push(body);
        return json({ id: `job_${captured.jobs.length}`, status: "QUEUED", ...body });
      }
      if (path === `/scenes/${SCENE_ID}/versions` && method === "POST") {
        captured.versions += 1;
        return json({
          version: { id: "sv", scene_id: SCENE_ID, version_number: 2, created_at: null },
          scene_spec: spec,
        });
      }
      if (path === `/scenes/${SCENE_ID}/versions`) {
        return json(
          captured.versions
            ? [{ id: "sv", scene_id: SCENE_ID, version_number: 2, created_at: null }]
            : [],
        );
      }
      if (path === "/jobs" && method === "GET") {
        return json(sketchDone ? [FINISHED_CAKE_SKETCH] : []);
      }
      if (path.endsWith("/relation-conflicts")) {
        return json([]);
      }
      return json([]);
    },
  );
  return captured;
}

async function openEditor(page: Page) {
  await page.goto(`/scenes/${SCENE_ID}/editor`);
  await expect(page.getByText("Scene loaded from API.")).toBeVisible({ timeout: 15_000 });
}

async function selectCake(page: Page) {
  await page.locator('[data-object-id="obj_cake"] rect').click();
  await expect(page.getByText("Selected: Cake").first()).toBeVisible();
}

test("generation buttons queue the right jobs after saving the scene", async ({ page }) => {
  const captured = await mockApi(page);
  await openEditor(page);

  await page.getByRole("button", { name: "Generate Blocking Layer" }).click();
  await expect(page.getByText(/Queued SKETCH as job_1/)).toBeVisible();
  await selectCake(page);
  await page.getByRole("button", { name: "Generate Wireframe" }).click();
  await expect(page.getByText(/Queued SKETCH as job_2/)).toBeVisible();

  const [blocking, wireframe] = captured.jobs;
  expect(blocking.job_type).toBe("SKETCH");
  expect((blocking.input as Record<string, unknown>).generation_mode).toBe("BLOCKING");
  expect((wireframe.input as Record<string, unknown>).target_object_id).toBe("obj_cake");
  expect((wireframe.input as Record<string, unknown>).generation_mode).toBe("OBJECT");
  expect(captured.specs.length).toBeGreaterThan(0); // persisted before queueing
});

test("full render refuses unanchored objects and objects without wireframes", async ({ page }) => {
  const captured = await mockApi(page);
  await openEditor(page);
  await selectCake(page);

  await page.getByRole("button", { name: "Render All Layers + Composite" }).click();
  await expect(page.getByText(/Anchor all objects before full render/)).toBeVisible();
  expect(captured.jobs).toHaveLength(0);

  await page.getByRole("button", { name: "Anchor", exact: true }).click();
  await page.getByRole("button", { name: "Render All Layers + Composite" }).click();
  await expect(page.getByText(/Generate or choose wireframes before full render/)).toBeVisible();
  expect(captured.jobs).toHaveLength(0);
});

test("full render queues each object with its wireframe, then a dependent composite", async ({
  page,
}) => {
  const captured = await mockApi(page, { sketchDone: true });
  await openEditor(page);
  await selectCake(page);
  await page.getByRole("button", { name: "Anchor", exact: true }).click();
  // The job list (polled by the job panel) supplies the finished wireframe.
  await expect(page.getByText("Wireframe Candidates (Cake)")).toBeVisible();

  await page.getByRole("button", { name: "Render All Layers + Composite" }).click();
  await expect(page.getByText(/Queued 1 object render job\(s\) in layer order/)).toBeVisible();

  const [render, composite] = captured.jobs;
  expect(render.job_type).toBe("OBJECT_RENDER");
  expect((render.input as Record<string, unknown>).wireframe_artifact_id).toBe("art_cake_wire");
  expect(composite.job_type).toBe("FINAL_COMPOSITE");
  expect(composite.depends_on_job_ids).toEqual(["job_1"]);
});

test("object tools rename and anchor through undoable commands", async ({ page }) => {
  const captured = await mockApi(page);
  await openEditor(page);
  await selectCake(page);

  await page.getByLabel("Selected object name").fill("Birthday Cake");
  await page.getByRole("button", { name: "Rename" }).click();
  await page.getByRole("button", { name: "Anchor", exact: true }).click();
  await expect(page.getByRole("button", { name: "Unanchor" })).toBeVisible();

  await expect
    .poll(() => captured.specs.at(-1)?.objects[0]?.metadata?.anchored, { timeout: 5000 })
    .toBe(true);
  expect(captured.specs.at(-1)?.objects[0]?.name).toBe("Birthday Cake");

  await page.getByRole("button", { name: "Undo" }).click();
  await expect(page.getByRole("button", { name: "Anchor", exact: true })).toBeVisible();
});

test("save version drains autosave, then posts the version", async ({ page }) => {
  const captured = await mockApi(page);
  await openEditor(page);

  await page.getByRole("button", { name: "Save Version" }).click();
  await expect(page.getByText("Saved version 2.")).toBeVisible();
  expect(captured.versions).toBe(1);
});
