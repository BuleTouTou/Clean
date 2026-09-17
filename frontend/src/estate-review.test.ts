import { expect, test } from "bun:test";
import { computed, reactive } from "vue";
import { candidateMembership } from "./estate-review";

test("partially available estate stays addable and updates after filling remaining buildings", () => {
  const group = reactive({ buildings: [
    { key: "a", rawBuilding: "1号楼", rows: [2], candidateIds: ["other"] },
    { key: "b", rawBuilding: "2号楼", rows: [3], candidateIds: ["target"] },
  ] });
  const membership = computed(() => candidateMembership(group, "target"));
  expect(membership.value).toBe("partial");
  group.buildings[0].candidateIds.push("target");
  expect(membership.value).toBe("all");
  expect(candidateMembership(group, "new-estate")).toBe("none");
});
