import type { BatchReplacement } from "./personnel";

// A lost response can be followed by a GET of a newer version. Retry still
// refers to the original submitted operation, rather than applying it twice.
export function batchAssignmentRequests(newKey: () => string = () => crypto.randomUUID()) {
  let previous: { intent: string; body: BatchReplacement } | undefined;
  return {
    reset() { previous = undefined; },
    prepare(groupKeys: string[], targetKey: string, analysisVersion: number, revision: number, persist: boolean): BatchReplacement {
      const keys = [...new Set(groupKeys)].sort();
      if (!keys.length || keys.length > 200) throw new Error("请选择1至200位需要修改的人员");
      if (!targetKey) throw new Error("请选择统一替换为哪位在册人员");
      const intent = JSON.stringify({ groupKeys: keys, targetKey, persist });
      if (previous?.intent === intent) return previous.body;
      const body = { groupKeys: keys, targetKey, analysisVersion, revision, persist, requestKey: newKey() };
      previous = { intent, body };
      return body;
    },
  };
}
