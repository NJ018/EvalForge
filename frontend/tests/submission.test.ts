import assert from "node:assert/strict";
import { describe, test } from "node:test";

import type { Dataset, Target } from "../app/evaluation-types.ts";
import {
  createSubmissionGuard,
  datasetSubmission,
  selectionAfterDatasetImport,
  selectionAfterTargetSave,
  targetSubmission,
} from "../app/submission.ts";

const projectPath = "/projects/project-1";

function deferred() {
  let resolve!: () => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<void>((done, fail) => {
    resolve = done;
    reject = fail;
  });
  return { promise, resolve, reject };
}

function target(overrides: Partial<Target> = {}): Target {
  return {
    target_id: "target-1",
    revision_id: "revision-1",
    name: "Support bot",
    version: 1,
    model_id: "mock/echo",
    ...overrides,
  };
}

function dataset(overrides: Partial<Dataset> = {}): Dataset {
  return {
    dataset_id: "dataset-1",
    version_id: "dataset-version-1",
    name: "Support questions",
    version: 1,
    case_count: 3,
    ...overrides,
  };
}

describe("submission guard", () => {
  test("ignores a second submission while the first is pending", async () => {
    const guard = createSubmissionGuard();
    const request = deferred();
    let calls = 0;

    const first = guard.run(async () => {
      calls += 1;
      await request.promise;
    });
    const second = guard.run(async () => {
      calls += 1;
    });

    assert.equal(guard.isPending(), true);
    assert.equal(await second, false);
    request.resolve();
    assert.equal(await first, true);
    assert.equal(calls, 1);
    assert.equal(guard.isPending(), false);
  });

  test("accepts a new submission after the pending one fails", async () => {
    const guard = createSubmissionGuard();
    const request = deferred();

    const failed = guard.run(() => request.promise);
    request.reject(new Error("network down"));
    await assert.rejects(failed, /network down/);

    assert.equal(guard.isPending(), false);
    let retried = false;
    assert.equal(
      await guard.run(async () => {
        retried = true;
      }),
      true,
    );
    assert.equal(retried, true);
  });

  test("accepts sequential submissions", async () => {
    const guard = createSubmissionGuard();
    let calls = 0;
    assert.equal(await guard.run(async () => void (calls += 1)), true);
    assert.equal(await guard.run(async () => void (calls += 1)), true);
    assert.equal(calls, 2);
  });
});

describe("target saves", () => {
  test("a saved model target becomes the selection, so the next save adds a revision", () => {
    const options = { model_id: "mock/echo", system_prompt: "Be brief." };

    const create = targetSubmission(projectPath, "", options, "Support bot");
    assert.deepEqual(create, {
      path: `${projectPath}/targets`,
      body: { model_id: "mock/echo", system_prompt: "Be brief.", name: "Support bot" },
    });

    const selection = selectionAfterTargetSave(target({ target_id: "target-7" }));
    assert.deepEqual(selection, { targetId: "target-7", targetType: "model" });

    const revise = targetSubmission(projectPath, selection.targetId, options, "Support bot");
    assert.deepEqual(revise, { path: "/targets/target-7/revisions", body: options });
  });

  test("a saved HTTP target keeps the HTTP form selected", () => {
    const saved = target({
      target_id: "target-8",
      model_id: null,
      http: {
        endpoint_id: "support-api",
        messages_field: "messages",
        case_id_field: null,
        response_path: "answer",
        timeout_seconds: 30,
        url: "https://support.example.test/answer",
        supports_idempotency: true,
      },
    });
    assert.deepEqual(selectionAfterTargetSave(saved), { targetId: "target-8", targetType: "http" });
  });

  test("a revision of a selected target keeps that target selected", () => {
    const revised = target({ target_id: "target-7", revision_id: "revision-2", version: 2 });
    assert.equal(selectionAfterTargetSave(revised).targetId, "target-7");
  });
});

describe("dataset imports", () => {
  test("an imported dataset becomes the selection, so the next import adds a version", () => {
    const create = datasetSubmission(projectPath, "", "{}\n", "Support questions");
    assert.deepEqual(create, {
      path: `${projectPath}/datasets`,
      body: { jsonl: "{}\n", name: "Support questions" },
    });

    const selection = selectionAfterDatasetImport(dataset({ dataset_id: "dataset-4", version_id: "v-1" }));
    assert.deepEqual(selection, { datasetId: "dataset-4", datasetVersion: "v-1" });

    const version = datasetSubmission(projectPath, selection.datasetId, "{}\n", "Support questions");
    assert.deepEqual(version, { path: "/datasets/dataset-4/versions", body: { jsonl: "{}\n" } });
  });

  test("a development split version is selected for the next run", () => {
    const imported = dataset({ version_id: "v-2", splits: ["development", "calibration"] });
    assert.equal(selectionAfterDatasetImport(imported).datasetVersion, "v-2");
  });

  test("a held-out import selects the dataset but not the version for a run", () => {
    const imported = dataset({ dataset_id: "dataset-5", version_id: "v-3", splits: ["held_out"] });
    assert.deepEqual(selectionAfterDatasetImport(imported), { datasetId: "dataset-5", datasetVersion: null });
  });
});
