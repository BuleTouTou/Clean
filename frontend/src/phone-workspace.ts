import { onScopeDispose, ref, watch } from "vue";
import type { RouteLocationNormalizedLoaded, Router } from "vue-router";

type TaskIdentity = { id: string };
interface WorkspaceOptions {
  route: Pick<RouteLocationNormalizedLoaded, "path" | "query">;
  replace: Router["replace"];
  fromReport: (reportId: number, key: string) => Promise<TaskIdentity>;
  isCurrentSession: () => boolean;
  onError: (error: unknown) => void;
}

// Keep task selection in this module instance. Other modules share the router,
// but must not clear this task or receive navigation from a late upload receipt.
export function usePhoneWorkspace(options: WorkspaceOptions) {
  const id = ref("");
  const importingReport = ref(false);
  let sequence = 0;
  let disposed = false;
  const reports = new Map<number, { key: string; promise?: Promise<TaskIdentity> }>();
  const available = () => !disposed && options.isCurrentSession();
  const active = () => options.route.path === "/phone-detection";

  async function syncUrl() {
    if (!available() || !active()) return;
    if (options.route.query.id === id.value && !options.route.query.reportId) return;
    await options.replace({ path: "/phone-detection", query: id.value ? { id: id.value } : {} });
  }

  function beginTaskRequest() {
    const request = ++sequence;
    return async (task: TaskIdentity) => {
      if (!available() || request !== sequence) return;
      id.value = task.id;
      await syncUrl();
    };
  }

  async function openTask(task: TaskIdentity) {
    importingReport.value = false;
    await beginTaskRequest()(task);
  }

  async function newTask() {
    sequence++;
    importingReport.value = false;
    id.value = "";
    await syncUrl();
  }

  watch(() => [options.route.path, options.route.query.id, options.route.query.reportId], async () => {
    if (!available() || !active()) return;
    const requestedId = options.route.query.id;
    if (typeof requestedId === "string" && requestedId) {
      if (id.value !== requestedId) {
        sequence++;
        importingReport.value = false;
        id.value = requestedId;
      }
      return;
    }
    const requestedReport = options.route.query.reportId;
    const reportId = typeof requestedReport === "string" ? Number(requestedReport) : NaN;
    if (Number.isSafeInteger(reportId) && reportId > 0) {
      const request = ++sequence;
      importingReport.value = true;
      id.value = "";
      let entry = reports.get(reportId);
      if (!entry) {
        entry = { key: `report-${reportId}-${crypto.randomUUID()}` };
        reports.set(reportId, entry);
      }
      const receipt = entry;
      try {
        // Reuse the same creation request and idempotency key on navigation or
        // a lost response. Restoring a module never starts paid detection.
        receipt.promise ??= options.fromReport(reportId, receipt.key).catch(error => {
          receipt.promise = undefined;
          throw error;
        });
        const task = await receipt.promise;
        if (reports.get(reportId) === receipt) reports.delete(reportId);
        if (!available() || request !== sequence) return;
        id.value = task.id;
        await syncUrl();
      } catch (error) {
        if (available() && request === sequence) options.onError(error);
      } finally {
        if (request === sequence) importingReport.value = false;
      }
      return;
    }
    // A menu link has no query. Returning through it resumes the local task.
    if (id.value && !importingReport.value) await syncUrl();
  }, { immediate: true });

  onScopeDispose(() => { disposed = true; sequence++; });
  return { id, importingReport, beginTaskRequest, openTask, newTask };
}
