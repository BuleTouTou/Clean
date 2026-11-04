/// <reference types="bun" />
import { afterEach, expect, test } from "bun:test";
import { parse, compileScript } from "@vue/compiler-sfc";
import * as Vue from "vue";
import * as VueRouter from "vue-router";
import { QueryClient } from "@tanstack/vue-query";
import type { Component, Ref } from "vue";
import type { UserInfo, UploadResponse } from "./api";
import { pollUpload } from "./upload";

// Exercise the real App template and Vue's cache lifecycle without a browser or new dependencies.
type HostNode = { type: string; parent: HostNode | null; children: HostNode[]; text?: string };
const node = (type: string): HostNode => ({ type, parent: null, children: [] });
const renderer = Vue.createRenderer<HostNode, HostNode>({
  patchProp() {},
  insert(child, parent, anchor = null) {
    if (child === anchor) return;
    if (child.parent) child.parent.children.splice(child.parent.children.indexOf(child), 1);
    child.parent = parent;
    const position = anchor ? parent.children.indexOf(anchor) : -1;
    parent.children.splice(position < 0 ? parent.children.length : position, 0, child);
  },
  remove(child) {
    if (child.parent) child.parent.children.splice(child.parent.children.indexOf(child), 1);
    child.parent = null;
  },
  createElement: node,
  createText: text => ({ ...node("text"), text }),
  createComment: text => ({ ...node("comment"), text }),
  setText: (target, text) => { target.text = text; },
  setElementText: (target, text) => { target.text = text; },
  parentNode: target => target.parent,
  nextSibling: target => target.parent?.children[target.parent.children.indexOf(target) + 1] ?? null,
});

const sessionKeys = ["clean-upload-task", "clean-mapping-task", "clean-building-review-task", "housing-cleaner-role-export-mode"];
const storageDescriptor = Object.getOwnPropertyDescriptor(globalThis, "sessionStorage");
const originalFetch = globalThis.fetch;
const disposals: Array<() => void> = [];
afterEach(() => {
  for (const dispose of disposals.splice(0)) dispose();
  globalThis.fetch = originalFetch;
  if (storageDescriptor) Object.defineProperty(globalThis, "sessionStorage", storageDescriptor);
  else Reflect.deleteProperty(globalThis, "sessionStorage");
});

function user(id: number): UserInfo {
  return { id, username: `user-${id}`, name: `用户${id}`, role: "user", mustChangePassword: false, isActive: true, createdAt: "2026-11-04T00:00:00Z" };
}

async function actualApp(authState: { user: UserInfo | null; loaded: boolean }, queryClient: QueryClient): Promise<Component> {
  const source = await Bun.file(new URL("./App.vue", import.meta.url)).text();
  const descriptor = parse(source).descriptor;
  const compiled = compileScript(descriptor, { id: "module-continuity", inlineTemplate: true, genDefaultAs: "AppUnderTest" }).content;
  const layout = Vue.defineComponent({
    setup(_props, { slots }) {
      const route = VueRouter.useRoute();
      // AppLayout switches its public/workspace branches, matching the real layout's slot lifecycle.
      return () => Vue.h("main", { key: ["/login", "/change-password"].includes(route.path) ? "public" : "workspace" }, slots.default?.());
    },
  });
  const modules: Record<string, unknown> = {
    vue: Vue,
    "vue-router": VueRouter,
    "@tanstack/vue-query": { useQueryClient: () => queryClient },
    "./auth": { authState },
    "./layouts/AppLayout.vue": { default: layout },
  };
  const injectable = compiled.replace(/^import\s+([\s\S]*?)\s+from\s+(["'])([^"']+)\2;?\s*$/gm, (_all, bindings: string, _quote, specifier: string) => {
    if (!(specifier in modules)) throw new Error(`Unsupported App import in lifecycle test: ${specifier}`);
    const expression = `modules[${JSON.stringify(specifier)}]`;
    const clean = bindings.trim();
    return clean.startsWith("{")
      ? `const ${clean.replace(/\s+as\s+/g, ": ")} = ${expression};`
      : `const ${clean} = ${expression}.default;`;
  });
  const javascript = new Bun.Transpiler({ loader: "ts" }).transformSync(injectable);
  return new Function("modules", javascript + "\nreturn AppUnderTest;")(modules) as Component;
}

type Entry = {
  state: { file: File | null; mapping: Record<string, string>; stage: string; result: UploadResponse | null };
  controller: AbortController;
  disposed: boolean;
  unitDrafts?: Ref<Record<string, string>>;
  beginUpload: () => Promise<void>;
};

async function harness(initialUser: UserInfo | null = user(1), initialPath = "/") {
  const saved = new Map<string, string>();
  const storage = {
    getItem: (key: string) => saved.get(key) ?? null,
    setItem: (key: string, value: string) => { saved.set(key, value); },
    removeItem: (key: string) => { saved.delete(key); },
  };
  Object.defineProperty(globalThis, "sessionStorage", { configurable: true, value: storage });
  const authState = Vue.reactive({ user: initialUser, loaded: true });
  const queryClient = new QueryClient();
  let clears = 0;
  const clear = queryClient.clear.bind(queryClient);
  queryClient.clear = () => { clears++; clear(); };
  const instances = new Map<string, Entry[]>();
  function page(name: string, withUnits = false) {
    return Vue.defineComponent({
      name,
      setup() {
        const state = Vue.reactive<Entry["state"]>({ file: null, mapping: {}, stage: "", result: null });
        const controller = new AbortController();
        const entry: Entry = { state, controller, disposed: false, beginUpload: async () => {
          state.result = await pollUpload("existing-task", stage => { state.stage = stage; }, controller.signal, "selected.xlsx");
        } };
        const previous = instances.get(name) ?? [];
        previous.push(entry); instances.set(name, previous);
        Vue.onBeforeUnmount(() => { entry.disposed = true; controller.abort(); });
        const unitDraft = Vue.defineComponent({ setup() {
          const drafts = Vue.ref<Record<string, string>>({});
          entry.unitDrafts = drafts;
          return () => Vue.h("span", JSON.stringify(drafts.value));
        } });
        return () => Vue.h("section", [Vue.h("p", state.stage), ...(withUnits ? [Vue.h(unitDraft)] : [])]);
      },
    });
  }
  const router = VueRouter.createRouter({
    history: VueRouter.createMemoryHistory(),
    routes: [
      { path: "/", component: page("CleaningWorkspace", true) },
      { path: "/phone-detection", component: page("PhoneDetectionWorkspace") },
      { path: "/reports", component: page("index") },
      { path: "/login", component: page("LoginPage") },
    ],
  });
  await router.push(initialPath);
  const app = renderer.createApp(await actualApp(authState, queryClient));
  app.use(router);
  app.mount(node("root"));
  await Vue.nextTick();
  disposals.push(() => { app.unmount(); clear(); });
  return { authState, queryClient, storage, instances, clears: () => clears,
    latest: (name: string) => instances.get(name)!.at(-1)!,
    navigate: async (path: string) => { await router.push(path); await Vue.nextTick(); },
  };
}

test("real App preserves the selected File, mapping and nested unit drafts across module switches", async () => {
  const app = await harness();
  const cleaning = app.latest("CleaningWorkspace");
  const selected = new File(["original bytes"], "selected.xlsx");
  cleaning.state.file = selected;
  cleaning.state.mapping = { 小区: "楼盘名称", 电话: "业主电话" };
  cleaning.unitDrafts!.value = { "unit-key": "人工核实草稿" };
  await app.navigate("/phone-detection");
  const phone = app.latest("PhoneDetectionWorkspace");
  phone.state.mapping = { taskId: "phone-task", provider: "MIAODAYUN" };
  expect(cleaning.controller.signal.aborted).toBe(false);
  await app.navigate("/reports");
  const reports = app.latest("index");
  await app.navigate("/");
  expect(app.latest("CleaningWorkspace")).toBe(cleaning);
  expect(cleaning.state.file).toBe(selected);
  expect(cleaning.state.mapping).toEqual({ 小区: "楼盘名称", 电话: "业主电话" });
  expect(cleaning.unitDrafts!.value).toEqual({ "unit-key": "人工核实草稿" });
  expect(reports.disposed).toBe(true);
  await app.navigate("/phone-detection");
  expect(app.latest("PhoneDetectionWorkspace")).toBe(phone);
  expect(phone.state.mapping.taskId).toBe("phone-task");
  await app.navigate("/reports");
  expect(app.instances.get("index")).toHaveLength(2);
  expect(app.instances.get("CleaningWorkspace")).toHaveLength(1);
  expect(app.instances.get("PhoneDetectionWorkspace")).toHaveLength(1);
});

test("an existing upload poll survives switching modules and completes in the same cleaning instance", async () => {
  const app = await harness();
  const cleaning = app.latest("CleaningWorkspace");
  let finish!: (response: Response) => void;
  const pending = new Promise<Response>(resolve => { finish = resolve; });
  const requests: Array<{ url: string; signal: AbortSignal | null | undefined }> = [];
  globalThis.fetch = (async (url: unknown, options?: RequestInit) => {
    requests.push({ url: String(url), signal: options?.signal });
    return pending;
  }) as typeof fetch;
  const polling = cleaning.beginUpload();
  await app.navigate("/phone-detection");
  expect(cleaning.controller.signal.aborted).toBe(false);
  expect(requests[0].signal?.aborted).toBe(false);
  const result = { sheets: [], received: { name: "selected.xlsx", size: 4, sizeMB: 0 } };
  finish(Response.json({ state: "complete", stage: "识别完成", result }));
  await polling;
  await app.navigate("/");
  expect(app.latest("CleaningWorkspace")).toBe(cleaning);
  expect(cleaning.state.result).toEqual(result);
  expect(cleaning.state.stage).toBe("识别完成");
  expect(requests.map(request => request.url)).toEqual(["/api/tasks/existing-task/upload"]);
});

test("account changes destroy cached workspaces and clear only the workflow storage and query cache", async () => {
  const app = await harness();
  const cleaning = app.latest("CleaningWorkspace");
  cleaning.state.file = new File(["private"], "selected.xlsx");
  await app.navigate("/phone-detection");
  const phone = app.latest("PhoneDetectionWorkspace");
  for (const key of sessionKeys) app.storage.setItem(key, "user-1-draft");
  app.storage.setItem("unrelated-setting", "preserved");
  app.queryClient.setQueryData(["private-report"], { owner: 1 });
  app.authState.user = user(2);
  // Private query/storage data must disappear synchronously, before the next render.
  expect(app.queryClient.getQueryData(["private-report"])).toBeUndefined();
  expect(app.clears()).toBe(1);
  for (const key of sessionKeys) expect(app.storage.getItem(key)).toBeNull();
  await Vue.nextTick();
  expect(cleaning.disposed).toBe(true);
  expect(phone.disposed).toBe(true);
  expect(cleaning.controller.signal.aborted).toBe(true);
  expect(app.queryClient.getQueryData(["private-report"])).toBeUndefined();
  for (const key of sessionKeys) expect(app.storage.getItem(key)).toBeNull();
  expect(app.storage.getItem("unrelated-setting")).toBe("preserved");
  expect(app.clears()).toBe(1);
  await app.navigate("/");
  expect(app.latest("CleaningWorkspace")).not.toBe(cleaning);
  expect(app.latest("CleaningWorkspace").state.file).toBeNull();
  expect(app.latest("CleaningWorkspace").unitDrafts!.value).toEqual({});
});

test("logging out aborts an in-flight upload poll and removes the user's cached workspace", async () => {
  const app = await harness();
  const cleaning = app.latest("CleaningWorkspace");
  let aborted = false;
  globalThis.fetch = ((_url: unknown, options?: RequestInit) => new Promise<Response>((_resolve, reject) => {
    options?.signal?.addEventListener("abort", () => { aborted = true; reject(new DOMException("已取消", "AbortError")); }, { once: true });
  })) as typeof fetch;
  const polling = cleaning.beginUpload().catch(error => error as Error);
  for (const key of sessionKeys) app.storage.setItem(key, "draft");
  app.authState.user = null;
  await app.navigate("/login");
  const result = await polling;
  expect(result).toBeInstanceOf(Error);
  expect((result as Error).name).toBe("AbortError");
  expect(aborted).toBe(true);
  expect(cleaning.disposed).toBe(true);
  for (const key of sessionKeys) expect(app.storage.getItem(key)).toBeNull();
  app.authState.user = user(1);
  await app.navigate("/");
  expect(app.latest("CleaningWorkspace")).not.toBe(cleaning);
  expect(app.latest("CleaningWorkspace").state.file).toBeNull();
});

test("initial account loading preserves existing refresh-recovery markers", async () => {
  const app = await harness(null, "/login");
  for (const key of sessionKeys) app.storage.setItem(key, "existing-task");
  app.authState.user = user(1);
  await app.navigate("/");
  expect(app.clears()).toBe(0);
  for (const key of sessionKeys) expect(app.storage.getItem(key)).toBe("existing-task");
});


type CleaningSetup = {
  kind: "sale" | "rent" | null; taskId: string; step: number;
  createTask: () => Promise<void>; confirmEstate: () => Promise<void>;
};
function pendingResult<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(done => { resolve = done; });
  return { promise, resolve };
}

async function actualCleaning(api: Record<string, (...args: unknown[]) => unknown>) {
  const saved = new Map<string, string>();
  const storage = { getItem: (key: string) => saved.get(key) ?? null,
    setItem: (key: string, value: string) => { saved.set(key, value); },
    removeItem: (key: string) => { saved.delete(key); } };
  Object.defineProperty(globalThis, "sessionStorage", { configurable: true, value: storage });
  const authState = Vue.reactive<{ user: UserInfo | null; loaded: boolean }>({ user: user(1), loaded: true });
  const messages: string[] = [];
  const noComponent = Vue.defineComponent({ render: () => Vue.h("span") });
  const ui = new Proxy({ useMessage: () => ({ success: (text: string) => messages.push(text), error: (text: string) => messages.push(text), warning: (text: string) => messages.push(text) }) },
    { get: (target, key) => key === "useMessage" ? target.useMessage : noComponent });
  const modules: Record<string, unknown> = {
    vue: Vue, "vue-router": VueRouter, "../auth": { authState },
    "naive-ui": ui, "../api": { api },
    "@tanstack/vue-query": {
      useQuery: () => ({}), useQueryClient: () => ({ invalidateQueries: async () => {} }),
      useMutation: ({ mutationFn }: { mutationFn: (...args: unknown[]) => unknown }) => ({ mutateAsync: mutationFn }),
    },
    "../response": { connectionError: () => null },
    "../role-export": { exportByRoleMode: () => {}, stepAfterCleaning: () => 9 },
    "../personnel": { personnel: {}, requestKeys: () => () => "test-request" },
    "../mapping": { checkMapping: () => {}, recoverMappingStatus: () => {}, waitForMapping: () => {} },
    "../upload": { pollUpload },
  };
  const source = await Bun.file(new URL("./pages/index.vue", import.meta.url)).text();
  const compiled = compileScript(parse(source).descriptor, { id: "actual-cleaning-race", genDefaultAs: "CleaningUnderTest" }).content;
  // Strip type imports before substituting dependencies. The complete, real setup code remains unchanged.
  const javascript = new Bun.Transpiler({ loader: "ts" }).transformSync(compiled);
  const injectable = javascript.replace(/^import\s+([\s\S]*?)\s+from\s+(["'])([^"']+)\2;?\s*$/gm, (_all, bindings: string, _quote, specifier: string) => {
    if (specifier.endsWith(".vue")) modules[specifier] = { default: noComponent };
    if (!(specifier in modules)) throw new Error(`Unsupported cleaning-page import in lifecycle test: ${specifier}`);
    const expression = `modules[${JSON.stringify(specifier)}]`;
    const clean = bindings.trim();
    return clean.startsWith("{") ? `const ${clean.replace(/\s+as\s+/g, ": ")} = ${expression};` : `const ${clean} = ${expression}.default;`;
  });
  const component = new Function("modules", injectable + "\nreturn CleaningUnderTest;")(modules);
  let state!: CleaningSetup;
  // Rendering the controls is unnecessary here; execute the real setup, mount hooks, cleanup and actions.
  component.render = () => { state = (Vue.getCurrentInstance() as unknown as { setupState: CleaningSetup }).setupState; return Vue.h("div"); };
  const router = VueRouter.createRouter({ history: VueRouter.createMemoryHistory(), routes: [{ path: "/", component: noComponent }] });
  await router.push("/");
  const app = renderer.createApp(component);
  app.use(router); app.mount(node("root")); await Vue.nextTick();
  disposals.push(() => app.unmount());
  return { state, authState, storage, messages, unmount: () => app.unmount() };
}

test("the real cleaning page ignores a late task-creation receipt after logout without deleting the next user's markers", async () => {
  const response = pendingResult<{ taskId: string; headers: string[] }>();
  let requests = 0;
  const app = await actualCleaning({ createTask: () => { requests++; return response.promise; } });
  app.state.kind = "sale";
  const creating = app.state.createTask();
  expect(requests).toBe(1);
  app.authState.user = null; app.unmount();
  for (const key of sessionKeys) app.storage.setItem(key, "next-user-task");
  response.resolve({ taskId: "logged-out-user-task", headers: [] });
  await creating;
  for (const key of sessionKeys) expect(app.storage.getItem(key)).toBe("next-user-task");
  expect(app.state.taskId).toBe("");
  expect(app.messages).toEqual([]);
});

test("the real cleaning page ignores a late estate-review receipt as soon as the account changes", async () => {
  const response = pendingResult<{ reviews: never[] }>();
  let requests = 0;
  const app = await actualCleaning({ buildingReview: () => { requests++; return response.promise; } });
  app.state.taskId = "first-user-task"; app.state.step = 4;
  const confirming = app.state.confirmEstate();
  expect(requests).toBe(1);
  // Cover the interval before Vue destroys the old component as well as its unmount cleanup.
  app.authState.user = user(2);
  for (const key of sessionKeys) app.storage.setItem(key, "second-user-task");
  response.resolve({ reviews: [] }); await confirming;
  for (const key of sessionKeys) expect(app.storage.getItem(key)).toBe("second-user-task");
  expect(app.state.step).toBe(4);
  expect(app.messages).toEqual([]);
});
