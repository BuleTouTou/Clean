import type { ExportResponse } from "./api";
import type { RoleAnalysis } from "./personnel";

export type RoleExportMode = "original" | "complete";

export function stepAfterCleaning(legacy: boolean, mode: RoleExportMode | null): number {
  return legacy || mode === "original" ? 7 : mode === "complete" ? 8 : 9;
}

type ExportServices = {
  baseline: (taskId: string, cleanOnly: boolean) => Promise<ExportResponse>;
  roles: (taskId: string) => Promise<Pick<RoleAnalysis, "analysisVersion" | "counts">>;
  completed: (taskId: string, body: unknown) => Promise<ExportResponse>;
};

export async function exportByRoleMode(taskId: string, cleanOnly: boolean, mode: RoleExportMode,
  services: ExportServices, requestKey: (body: unknown) => string): Promise<ExportResponse> {
  if (mode === "original") return services.baseline(taskId, cleanOnly);
  const analysis = await services.roles(taskId);
  if (analysis.counts.unassignedNames) throw new Error("请先完成角色人分配，或选择不完善角色人直接导出");
  const body = { analysisVersion: analysis.analysisVersion, cleanOnly };
  return services.completed(taskId, { ...body, requestKey: requestKey(body) });
}
