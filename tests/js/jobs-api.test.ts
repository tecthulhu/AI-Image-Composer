import { afterEach, describe, expect, it, vi } from "vitest";

import { createEmptySceneSpec } from "../../packages/shared/src/scenespec";
import { buildGenerationInput, cancelJob, createJob, listJobs } from "../../apps/web/src/api/jobs";

describe("jobs api client", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("submits a create job request and returns the queued job", async () => {
    const queuedJob = {
      id: "job_123",
      scene_id: "scene_123",
      job_type: "SKETCH",
      status: "QUEUED",
      priority: 0,
      input_hash: "sha256:abc",
      input: { source: "test" },
      output_artifact_ids: [],
      logs: [],
      error: null,
      started_at: null,
      finished_at: null,
      created_at: "2026-03-03T00:00:00Z",
    };

    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(new Response(JSON.stringify(queuedJob), { status: 200 }));

    const result = await createJob({
      scene_id: "scene_123",
      job_type: "SKETCH",
      input: { source: "test" },
    });

    expect(result.id).toBe("job_123");
    expect(fetchMock).toHaveBeenCalledTimes(1);

    const [url, requestInit] = fetchMock.mock.calls[0] ?? [];
    expect(url).toBe("/api/jobs");
    expect(requestInit).toBeDefined();
    expect((requestInit as RequestInit).method).toBe("POST");

    const body = JSON.parse(String((requestInit as RequestInit).body));
    expect(body).toMatchObject({
      scene_id: "scene_123",
      job_type: "SKETCH",
      priority: 0,
      input: { source: "test" },
    });
  });

  it("sends job dependencies and defaults them to an empty list", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async () => new Response(JSON.stringify({ id: "job_x" })));

    await createJob({
      scene_id: "scene_1",
      job_type: "FINAL_COMPOSITE",
      depends_on_job_ids: ["job_a", "job_b"],
    });
    await createJob({ scene_id: "scene_1", job_type: "SKETCH" });

    const bodies = fetchMock.mock.calls.map(([, init]) =>
      JSON.parse(String((init as RequestInit).body)),
    );
    expect(bodies[0].depends_on_job_ids).toEqual(["job_a", "job_b"]);
    expect(bodies[1].depends_on_job_ids).toEqual([]);
  });

  it("cancels a job and surfaces a conflict when it already started", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(new Response(JSON.stringify({ id: "job_1", status: "CANCELED" })))
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({ detail: "Only queued jobs can be canceled (job is RUNNING)" }),
          { status: 409 },
        ),
      );

    const canceled = await cancelJob("job_1");
    expect(canceled.status).toBe("CANCELED");
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/jobs/job_1/cancel");
    expect((fetchMock.mock.calls[0]?.[1] as RequestInit).method).toBe("POST");

    await expect(cancelJob("job_2")).rejects.toThrow("job is RUNNING");
  });

  it("surfaces API error details on failed job creation", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ detail: "Scene not found" }), { status: 404 }),
    );

    await expect(
      createJob({
        scene_id: "scene_missing",
        job_type: "FINAL_COMPOSITE",
      }),
    ).rejects.toThrow("Scene not found");
  });

  it("lists jobs with scene and status filters", async () => {
    const jobs = [
      {
        id: "job_1",
        scene_id: "scene_123",
        job_type: "SKETCH",
        status: "RUNNING",
        priority: 0,
        input_hash: null,
        input: {},
        output_artifact_ids: [],
        logs: ["Job claimed by worker"],
      },
    ];

    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(new Response(JSON.stringify(jobs), { status: 200 }));

    const result = await listJobs({ sceneId: "scene_123", status: "RUNNING" });

    expect(result).toHaveLength(1);
    expect(result[0]?.id).toBe("job_1");

    const [url] = fetchMock.mock.calls[0] ?? [];
    expect(url).toBe("/api/jobs?scene_id=scene_123&status=RUNNING");
  });

  it("builds generation input with scene snapshot metadata", () => {
    const sceneSpec = createEmptySceneSpec("scene_input_1", "Input Test Scene");

    const input = buildGenerationInput(sceneSpec, {
      targetObjectId: "obj_1",
      targetZoneId: "zone_1",
      sourceArtifactId: "art_comp",
    });

    expect(input.scene_spec).toMatchObject({
      scene: {
        id: "scene_input_1",
      },
    });
    expect(input.target_object_id).toBe("obj_1");
    expect(input.target_zone_id).toBe("zone_1");
    expect(input.source_artifact_id).toBe("art_comp");
    expect(input.requested_from).toBe("web_editor");
    expect(typeof input.requested_at).toBe("string");
  });
});
