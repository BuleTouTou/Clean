import type { EstateReviewGroup } from "./api";

// 小区卡片是逐栋候选的并集；是否完成添加必须逐栋检查。
export function candidateMembership(group: Pick<EstateReviewGroup, "buildings">, candidateId: string): "none" | "partial" | "all" {
  const count = group.buildings.filter((building) => building.candidateIds.includes(candidateId)).length;
  if (!count) return "none";
  return count === group.buildings.length ? "all" : "partial";
}
