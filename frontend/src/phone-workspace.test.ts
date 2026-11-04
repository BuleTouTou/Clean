import { afterEach, expect, test } from "bun:test";
import { effectScope, nextTick, reactive } from "vue";
import type { EffectScope } from "vue";
import type { RouteLocationNormalizedLoaded } from "vue-router";
import { usePhoneWorkspace } from "./phone-workspace";

const scopes: EffectScope[] = [];
afterEach(() => { for (const scope of scopes.splice(0)) scope.stop(); });
const settle = async () => { await nextTick(); await Promise.resolve(); await nextTick(); };
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
function fixture(initialQuery: Record<string, string> = {}, initialPath = "/phone-detection") {
  const route = reactive<Pick<RouteLocationNormalizedLoaded, "path" | "query">>({ path: initialPath, query: initialQuery });
  const navigations: unknown[] = [], imports: { report: number; key: string; pending: ReturnType<typeof deferred<{ id: string }>> }[] = [], errors: unknown[] = [];
  let currentSession = true;
  const scope = effectScope(); scopes.push(scope);
  const workspace = scope.run(() => usePhoneWorkspace({
    route,
    replace: async target => {
      navigations.push(target);
      const location = target as { path: string; query: Record<string, string> };
      route.path = location.path; route.query = location.query;
    },
    fromReport: (report, key) => { const pending = deferred<{ id: string }>(); imports.push({ report, key, pending }); return pending.promise; },
    isCurrentSession: () => currentSession,
    onError: error => errors.push(error),
  }))!;
  const navigate = async (path: string, query: Record<string, string> = {}) => { route.path = path; route.query = query; await settle(); };
  return { route, workspace, navigations, imports, errors, scope, navigate, leaveSession: () => { currentSession = false; } };
}

test("menu return resumes the local task and restores its refreshable URL", async () => {
  const f = fixture({ id: "task-a" });
  expect(f.workspace.id.value).toBe("task-a");
  await f.navigate("/reports", { id: "unrelated", reportId: "50" });
  expect(f.workspace.id.value).toBe("task-a"); expect(f.imports).toHaveLength(0);
  await f.navigate("/phone-detection");
  expect(f.workspace.id.value).toBe("task-a"); expect(f.route.query).toEqual({ id: "task-a" });
});

test("history selection and explicit new task replace or clear the saved selection", async () => {
  const f = fixture({ id: "task-a" });
  await f.workspace.openTask({ id: "task-b" }); await settle();
  expect(f.route.query.id).toBe("task-b");
  await f.workspace.newTask(); await settle();
  expect(f.workspace.id.value).toBe(""); expect(f.route.query).toEqual({});
  await f.navigate("/personnel"); await f.navigate("/phone-detection");
  expect(f.workspace.id.value).toBe("");
});

test("an upload completed in another module saves the task without pulling the user back", async () => {
  const f = fixture(); const complete = f.workspace.beginTaskRequest();
  await f.navigate("/personnel"); await complete({ id: "uploaded-task" });
  expect(f.workspace.id.value).toBe("uploaded-task"); expect(f.route.path).toBe("/personnel"); expect(f.navigations).toHaveLength(0);
  await f.navigate("/phone-detection"); expect(f.route.query.id).toBe("uploaded-task");
});

test("a late upload cannot overwrite an explicitly selected task", async () => {
  const f = fixture(); const complete = f.workspace.beginTaskRequest();
  await f.navigate("/phone-detection", { id: "newer-task" }); await complete({ id: "old-upload" });
  expect(f.workspace.id.value).toBe("newer-task"); expect(f.route.query.id).toBe("newer-task");
});

test("explicit report navigation replaces the cached task and only creates a draft", async () => {
  const f = fixture({ id: "task-a" }); await f.navigate("/phone-detection", { reportId: "12" });
  expect(f.imports).toHaveLength(1); expect(f.workspace.importingReport.value).toBe(true); expect(f.workspace.id.value).toBe("");
  f.imports[0].pending.resolve({ id: "report-draft" }); await settle();
  expect(f.workspace.id.value).toBe("report-draft"); expect(f.route.query).toEqual({ id: "report-draft" }); expect(f.workspace.importingReport.value).toBe(false);
});

test("late report responses cannot override a newer report navigation", async () => {
  const f = fixture({ reportId: "1" }); await f.navigate("/phone-detection", { reportId: "2" });
  f.imports[1].pending.resolve({ id: "new-report" }); await settle();
  f.imports[0].pending.resolve({ id: "old-report" }); await settle();
  expect(f.workspace.id.value).toBe("new-report"); expect(f.route.query.id).toBe("new-report");
});

test("report completion outside the module does not navigate; a new explicit import gets a fresh snapshot", async () => {
  const f = fixture({ reportId: "3" }); await f.navigate("/reports");
  f.imports[0].pending.resolve({ id: "report-task" }); await settle();
  expect(f.route.path).toBe("/reports"); expect(f.workspace.id.value).toBe("report-task");
  await f.navigate("/phone-detection", { reportId: "3" }); await settle();
  expect(f.imports).toHaveLength(2);
  expect(f.imports[1].key).not.toBe(f.imports[0].key);
  f.imports[1].pending.resolve({ id: "updated-report-task" }); await settle();
  expect(f.route.query.id).toBe("updated-report-task");
});

test("a failed report response retries with the original idempotency key", async () => {
  const f = fixture({ reportId: "4" }); const key = f.imports[0].key;
  f.imports[0].pending.reject(new Error("lost response")); await settle(); expect(f.errors).toHaveLength(1);
  await f.navigate("/reports"); await f.navigate("/phone-detection", { reportId: "4" });
  expect(f.imports).toHaveLength(2); expect(f.imports[1].key).toBe(key);
});

test("logout or disposal prevents a pending completion from restoring an old account task", async () => {
  const first = fixture(); const complete = first.workspace.beginTaskRequest(); first.leaveSession(); await complete({ id: "old-account" });
  expect(first.workspace.id.value).toBe(""); expect(first.navigations).toHaveLength(0);
  const second = fixture({ reportId: "5" }); second.scope.stop(); second.imports[0].pending.resolve({ id: "disposed-task" }); await settle();
  expect(second.workspace.id.value).toBe(""); expect(second.navigations).toHaveLength(0);
});

test("report-like queries in other modules never import a phone task", async () => {
  const f = fixture({ reportId: "6" }, "/reports"); expect(f.imports).toHaveLength(0);
  await f.navigate("/phone-detection", { reportId: "6" }); expect(f.imports).toHaveLength(1);
});


test("leaving and returning while the same report import is pending reuses one request", async () => {
  const f = fixture({ reportId: "7" });
  await f.navigate("/reports"); await f.navigate("/phone-detection", { reportId: "7" });
  expect(f.imports).toHaveLength(1);
  f.imports[0].pending.resolve({ id: "one-report-task" }); await settle();
  expect(f.workspace.id.value).toBe("one-report-task");
  expect(f.route.query.id).toBe("one-report-task");
});
