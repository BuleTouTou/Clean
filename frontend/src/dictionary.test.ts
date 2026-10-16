import { describe, expect, test } from "bun:test";
import { QueryClient, QueryObserver, focusManager } from "@tanstack/vue-query";
import { api } from "./api";
import { aliasConflictKeys, buildingCards, dictionaryListQueryPolicy, filterBuildingCards, splitAliases, unitText } from "./dictionary";

describe("dictionary query loading", () => {
  test("leaving a dictionary query aborts its pending HTTP request", async () => {
    const originalFetch = globalThis.fetch;
    let aborted = false;
    globalThis.fetch = ((_url: unknown, options: RequestInit) => new Promise<Response>((_resolve, reject) => {
      options.signal?.addEventListener("abort", () => {
        aborted = true;
        reject(new DOMException("Aborted", "AbortError"));
      }, { once: true });
    })) as typeof fetch;
    try {
      const controller = new AbortController();
      const request = api.dictionary({ q: "名都园", page: 1, pageSize: 5 }, controller.signal);
      controller.abort();
      await expect(request).rejects.toThrow("连接暂时中断");
      expect(aborted).toBe(true);
    } finally { globalThis.fetch = originalFetch; }
  });

  test("a manual refresh keeps an existing result available without returning to pending", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { gcTime: Infinity } } });
    let finish!: (value: string[]) => void;
    const observer = new QueryObserver(client, {
      ...dictionaryListQueryPolicy, queryKey: ["dictionary-refresh"],
      queryFn: () => new Promise<string[]>(resolve => { finish = resolve; }),
    });
    const unsubscribe = observer.subscribe(() => {});
    try {
      expect(observer.getCurrentResult().isPending).toBe(true);
      finish(["已加载的楼盘"]);
      await observer.refetch();
      const refresh = observer.refetch();
      expect(observer.getCurrentResult().isFetching).toBe(true);
      expect(observer.getCurrentResult().isPending).toBe(false);
      expect(observer.getCurrentResult().data).toEqual(["已加载的楼盘"]);
      finish(["刷新后的楼盘"]);
      await refresh;
      expect(observer.getCurrentResult().data).toEqual(["刷新后的楼盘"]);
    } finally { unsubscribe(); client.clear(); }
  });

  test("returning to the window does not start another stale dictionary request", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { gcTime: Infinity } } });
    const key = ["dictionary-focus"];
    client.setQueryData(key, ["原结果"]);
    let calls = 0;
    const observer = new QueryObserver(client, {
      ...dictionaryListQueryPolicy, staleTime: 0, refetchOnMount: false, queryKey: key,
      queryFn: async () => { calls++; return ["新结果"]; },
    });
    client.mount();
    const unsubscribe = observer.subscribe(() => {});
    try {
      focusManager.setFocused(false); focusManager.setFocused(true);
      await new Promise(resolve => setTimeout(resolve, 0));
      expect(calls).toBe(0);
      await observer.refetch();
      expect(calls).toBe(1);
      expect(observer.getCurrentResult().data).toEqual(["新结果"]);
    } finally { unsubscribe(); client.unmount(); client.clear(); focusManager.setFocused(undefined); }
  });

  test("a failed dictionary request ends loading immediately instead of repeated retries", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: 3, retryDelay: 0, gcTime: Infinity } } });
    let calls = 0;
    const observer = new QueryObserver(client, {
      ...dictionaryListQueryPolicy, queryKey: ["dictionary-failure"],
      queryFn: async () => { calls++; throw new Error("连接中断"); },
    });
    const unsubscribe = observer.subscribe(() => {});
    try {
      const result = await observer.refetch();
      expect(result.isError).toBe(true);
      expect(result.isFetching).toBe(false);
      expect(calls).toBe(1);
    } finally { unsubscribe(); client.clear(); }
  });
});

describe("dictionary display and alias drafts", () => {
  test("keeps literal zero, unknown unit and a missing building distinct", () => {
    expect(unitText("0")).toBe("0");
    expect(unitText(0)).toBe("0");
    expect(unitText("")).toBe("未提供");
    expect(buildingCards([])).toEqual([]);
  });
  test("parses all supported separators without rewriting alias identity", () => {
    expect(splitAliases(" 甲，乙、甲;丙；丁/戊|己\n G区 ")).toEqual(["甲", "乙", "丙", "丁", "戊", "己", "G区"]);
    expect(splitAliases("A区,a区")).toEqual(["A区", "a区"]);
    expect(splitAliases("\n ")).toEqual([]);
  });
  test("only acknowledges conflict identities returned by the server", () => {
    expect(aliasConflictKeys([{ key: "a" }, { id: "b" }, { key: "a" }, { message: "未知" }])).toEqual(["a", "b"]);
  });
  test("keeps every unit with its exact building, retaining raw rows and duplicates", () => {
    const rows = [
      { building: "1号楼", unit: 0, rawCount: 2, sourceFields: { 单元: 0 } },
      { building: "2号楼", unit: "东单元", rawCount: 1, sourceFields: { 单元: "东单元" } },
      { building: "1号楼", unit: "", rawCount: 1, sourceFields: { 单元: "" } },
      { building: "1号楼", unit: "0", rawCount: 1, sourceFields: { 单元: "0", 其他: "另一来源行" } },
      { building: "1栋", unit: "西单元", rawCount: 1, sourceFields: { 单元: "西单元" } },
    ];
    const cards = buildingCards(rows);
    expect(cards.map(card => card.building)).toEqual(["1号楼", "2号楼", "1栋"]);
    expect(cards[0].units.map(unit => unit.value)).toEqual(["0", ""]);
    expect(cards[0].unitCount).toBe(1);
    expect(cards[0].rawCount).toBe(4);
    expect(cards[0].duplicateCount).toBe(1);
    expect(cards[0].units[0].rawCount).toBe(3);
    expect(cards[0].units[0].rows).toEqual([rows[0], rows[3]]);
    expect(cards[1].units.map(unit => unit.value)).toEqual(["东单元"]);
    expect(cards[2].units.map(unit => unit.value)).toEqual(["西单元"]);
    expect(filterBuildingCards(cards, " 2号 ")).toEqual([cards[1]]);
    expect(filterBuildingCards(cards, "不存在")).toEqual([]);
    expect(filterBuildingCards(cards, "")).toEqual(cards);
  });
});
