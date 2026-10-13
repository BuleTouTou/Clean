import { expect, test } from "bun:test";
import { batchAssignmentRequests } from "./role-selection";

test("names selected across pages form one request without duplicates", () => {
  const requests = batchAssignmentRequests(() => "operation");
  const body = requests.prepare(["姓名乙", "姓名甲", "姓名乙"], "同一目标", 4, 8, true);
  expect(body.groupKeys).toEqual(["姓名乙", "姓名甲"].sort());
  expect(body.targetKey).toBe("同一目标");
  expect(body.requestKey).toBe("operation");
});

test("lost response retry preserves the submitted version even after status readback", () => {
  let keys = 0;
  const requests = batchAssignmentRequests(() => String(++keys));
  const submitted = requests.prepare(["甲", "乙"], "目标", 1, 3, true);
  const retry = requests.prepare(["乙", "甲"], "目标", 2, 4, true);
  expect(retry).toBe(submitted);
  expect(retry.analysisVersion).toBe(1);
  expect(retry.revision).toBe(3);
  expect(keys).toBe(1);
});

test("new selection, new target, changed persistence or explicit refresh starts a new operation", () => {
  let keys = 0;
  const requests = batchAssignmentRequests(() => String(++keys));
  expect(requests.prepare(["甲"], "一", 1, 2, true).requestKey).toBe("1");
  expect(requests.prepare(["甲", "乙"], "一", 1, 2, true).requestKey).toBe("2");
  expect(requests.prepare(["甲", "乙"], "二", 1, 2, true).requestKey).toBe("3");
  expect(requests.prepare(["甲", "乙"], "二", 1, 2, false).requestKey).toBe("4");
  requests.reset();
  expect(requests.prepare(["甲", "乙"], "二", 2, 3, false).requestKey).toBe("5");
});

test("empty selection or missing target cannot submit", () => {
  const requests = batchAssignmentRequests();
  expect(() => requests.prepare([], "目标", 1, 1, true)).toThrow("请选择");
  expect(() => requests.prepare(["甲"], "", 1, 1, true)).toThrow("在册人员");
});
