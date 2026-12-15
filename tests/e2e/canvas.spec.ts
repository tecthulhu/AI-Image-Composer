import { expect, test, type Locator, type Page } from "@playwright/test";

import { createEmptySceneSpec, type SceneSpec } from "../../packages/shared/src/scenespec";

/**
 * Canvas pointer behaviour in a real browser. Assertions are made in screen space
 * (things must move exactly as far as the cursor), so they don't depend on the
 * app's own coordinate math. Each test runs at several window sizes because the
 * SVG is letterboxed differently at each, which is where the old mapping broke.
 */

const SCENE_ID = "scene_e2e";
const BOX = { x: 200, y: 160, width: 160, height: 100 };
const TOLERANCE_PX = 1.5;

function sceneFixture(): SceneSpec {
  const spec = createEmptySceneSpec(SCENE_ID, "E2E Scene");
  spec.layers = [
    {
      id: "layer_bg",
      type: "BACKGROUND",
      name: "Background",
      order: 1,
      visible: true,
      locked: false,
    },
    { id: "layer_obj", type: "OBJECT", name: "Objects", order: 2, visible: true, locked: false },
  ] as SceneSpec["layers"];
  spec.objects = [
    {
      id: "obj_box",
      layer_id: "layer_obj",
      name: "Box",
      kind: "prop",
      prompt: "a box",
      negative_prompt: "",
      transform: {
        ...BOX,
        scale_x: 1,
        scale_y: 1,
        rotation_deg: 0,
        z_index: 0,
        anchor: "top_left",
      },
      status: "DRAFT",
      metadata: {},
    },
  ] as SceneSpec["objects"];
  return spec;
}

/** Mock the API; returns the specs the app autosaved (PUT /spec bodies). */
async function mockApi(page: Page): Promise<SceneSpec[]> {
  const saved: SceneSpec[] = [];
  const spec = sceneFixture();
  // Match API calls only: Vite also serves source modules under /src/api/.
  await page.route(
    (url) => url.pathname.startsWith("/api/"),
    async (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname.replace(/^\/api/, "");
      const json = (body: unknown) => route.fulfill({ json: body });

      if (path === `/scenes/${SCENE_ID}/spec` && request.method() === "PUT") {
        const body = request.postDataJSON() as SceneSpec;
        saved.push(body);
        return json(body);
      }
      if (path === `/scenes/${SCENE_ID}/spec`) {
        return json(spec);
      }
      if (path.endsWith("/relation-conflicts")) {
        return json([]);
      }
      // versions, jobs, artifacts listings: empty.
      return json([]);
    },
  );
  return saved;
}

async function openEditor(page: Page): Promise<Locator> {
  await page.goto(`/scenes/${SCENE_ID}/editor`);
  await expect(page.getByText("Scene loaded from API.")).toBeVisible({ timeout: 15_000 });
  const box = page.locator('[data-object-id="obj_box"] rect');
  await box.scrollIntoViewIfNeeded();
  await expect(box).toBeVisible();
  await settle(page);
  return box;
}

/**
 * Status messages render above the canvas, so the page layout can shift while a
 * test runs (by a text line at narrow widths). Wait until the SVG stops moving.
 */
async function settle(page: Page) {
  let last = "";
  await expect
    .poll(
      async () => {
        const rect = await page.locator(".canvas-svg").boundingBox();
        const now = JSON.stringify(rect);
        const stable = now === last;
        last = now;
        return stable;
      },
      { intervals: [150], timeout: 10_000 },
    )
    .toBe(true);
}

/**
 * Bounding box relative to the SVG element. The SVG moves with page layout but not
 * with pan/zoom, so comparisons between two measurements ignore layout shifts.
 */
async function rectOf(locator: Locator) {
  const [rect, svg] = await Promise.all([
    locator.boundingBox(),
    locator.page().locator(".canvas-svg").boundingBox(),
  ]);
  if (!rect || !svg) {
    throw new Error("element has no bounding box");
  }
  return { x: rect.x - svg.x, y: rect.y - svg.y, width: rect.width, height: rect.height };
}

/** Convert an SVG-relative point to page coordinates for the mouse, right now. */
async function toPage(page: Page, point: { x: number; y: number }) {
  await settle(page);
  const svg = await page.locator(".canvas-svg").boundingBox();
  return { x: point.x + svg!.x, y: point.y + svg!.y };
}

function center(rect: { x: number; y: number; width: number; height: number }) {
  return { x: rect.x + rect.width / 2, y: rect.y + rect.height / 2 };
}

async function dragBy(page: Page, relFrom: { x: number; y: number }, dx: number, dy: number) {
  const from = await toPage(page, relFrom);
  await page.mouse.move(from.x, from.y);
  await page.mouse.down();
  await page.mouse.move(from.x + dx, from.y + dy, { steps: 12 });
  await page.mouse.up();
}

const VIEWPORTS = [
  { name: "wide", width: 1680, height: 1000 },
  { name: "medium", width: 1180, height: 900 },
  { name: "narrow", width: 820, height: 900 },
];

for (const viewport of VIEWPORTS) {
  test.describe(`canvas at ${viewport.name} (${viewport.width}x${viewport.height})`, () => {
    test.use({ viewport: { width: viewport.width, height: viewport.height } });

    test("a dragged object follows the cursor exactly and is saved in scene units", async ({
      page,
    }) => {
      const saved = await mockApi(page);
      const box = await openEditor(page);
      const before = await rectOf(box);
      // Screen px per scene unit, straight from the browser (bounding boxes include
      // the stroke, so they can't be used for this).
      const pxPerUnit = await page.evaluate(
        () => document.querySelector<SVGGElement>(".canvas-svg > g")!.getScreenCTM()!.a,
      );

      await dragBy(page, center(before), 90, 60);

      await settle(page);
      const after = await rectOf(box);
      expect(Math.abs(after.x - before.x - 90)).toBeLessThan(TOLERANCE_PX);
      expect(Math.abs(after.y - before.y - 60)).toBeLessThan(TOLERANCE_PX);

      // Autosave writes the move converted to scene units.
      await expect.poll(() => saved.length, { timeout: 5000 }).toBeGreaterThan(0);
      const moved = saved.at(-1)!.objects[0]!.transform!;
      expect(moved.x).toBeCloseTo(BOX.x + 90 / pxPerUnit, 0);
      expect(moved.y).toBeCloseTo(BOX.y + 60 / pxPerUnit, 0);
    });

    test("a whole drag is a single undo step", async ({ page }) => {
      await mockApi(page);
      const box = await openEditor(page);
      const before = await rectOf(box);

      await dragBy(page, center(before), 120, 40);
      await page.locator("body").press("Control+z");

      await settle(page);
      const after = await rectOf(box);
      expect(Math.abs(after.x - before.x)).toBeLessThan(TOLERANCE_PX);
      expect(Math.abs(after.y - before.y)).toBeLessThan(TOLERANCE_PX);
    });

    test("panning empty canvas moves the scene exactly with the cursor", async ({ page }) => {
      await mockApi(page);
      const box = await openEditor(page);
      const before = await rectOf(box);
      // Empty board area well to the left of the box.
      const start = { x: before.x - 0.6 * before.width, y: before.y + before.height + 20 };

      await dragBy(page, start, -50, 35);

      await settle(page);
      const after = await rectOf(box);
      expect(Math.abs(after.x - before.x + 50)).toBeLessThan(TOLERANCE_PX);
      expect(Math.abs(after.y - before.y - 35)).toBeLessThan(TOLERANCE_PX);
    });

    test("a drawn rect zone lands exactly where it was dragged", async ({ page }) => {
      await mockApi(page);
      const box = await openEditor(page);
      await page.getByRole("button", { name: "Draw Rect" }).click();
      // The button is further down the page: clicking it may scroll the canvas.
      await box.scrollIntoViewIfNeeded();
      const anchor = await rectOf(box);
      const start = { x: anchor.x + anchor.width + 30, y: anchor.y };

      await dragBy(page, start, 110, 70);

      await settle(page);
      const zone = await rectOf(page.locator("rect.canvas-zone").first());
      expect(Math.abs(zone.x - start.x)).toBeLessThan(TOLERANCE_PX);
      expect(Math.abs(zone.y - start.y)).toBeLessThan(TOLERANCE_PX);
      expect(Math.abs(zone.width - 110)).toBeLessThan(TOLERANCE_PX);
      expect(Math.abs(zone.height - 70)).toBeLessThan(TOLERANCE_PX);
    });

    test("wheel zooms about the cursor without scrolling the page", async ({ page }) => {
      await mockApi(page);
      const box = await openEditor(page);
      const before = await rectOf(box);
      const pivot = center(before);
      // Precondition: the page can scroll, so "did not scroll" is meaningful.
      expect(
        await page.evaluate(() => document.documentElement.scrollHeight > window.innerHeight),
      ).toBe(true);
      const scrollBefore = await page.evaluate(() => window.scrollY);

      const pagePivot = await toPage(page, pivot);
      await page.mouse.move(pagePivot.x, pagePivot.y);
      await page.mouse.wheel(0, -100);

      await expect.poll(async () => (await rectOf(box)).width).toBeGreaterThan(before.width);
      await settle(page);
      const after = await rectOf(box);
      const pivotAfter = center(after);
      expect(Math.abs(pivotAfter.x - pivot.x)).toBeLessThan(TOLERANCE_PX);
      expect(Math.abs(pivotAfter.y - pivot.y)).toBeLessThan(TOLERANCE_PX);
      expect(await page.evaluate(() => window.scrollY)).toBe(scrollBefore);
    });
  });
}
