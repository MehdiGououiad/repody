import { dequal } from "dequal";
import { followRenames } from "@/lib/rules/references";
import type { DocumentDef, SchemaField, WorkflowRule } from "@/lib/types";

type Content = {
  name: string;
  documents: DocumentDef[];
  rules: WorkflowRule[];
  alwaysApprove: boolean;
};

/** One difference between two versions of a workflow. `item` is the name it has now, or had. */
export type WorkflowChange =
  | { kind: "workflowRenamed" | "approvalAlways" | "approvalWhenNeeded"; item: string }
  | { kind: "documentAdded" | "documentRemoved" | "documentChanged"; item: string }
  | { kind: "documentRenamed" | "ruleRenamed"; item: string; before: string }
  | { kind: "fieldAdded" | "fieldRemoved" | "fieldChanged"; item: string; document: string }
  | { kind: "fieldRenamed"; item: string; before: string; document: string }
  | { kind: "ruleAdded" | "ruleRemoved" | "ruleChanged"; item: string };

/** Each item with its earlier self, then the items that are gone. */
function pairById<T extends { id: string }>(before: readonly T[], after: readonly T[]) {
  const earlier = new Map(before.map((item) => [item.id, item]));
  const kept = new Set(after.map((item) => item.id));
  return [
    ...after.map((item) => ({ was: earlier.get(item.id), is: item as T | undefined })),
    ...before
      .filter((item) => !kept.has(item.id))
      .map((item) => ({ was: item as T | undefined, is: undefined })),
  ];
}

function fieldChanges(
  before: readonly SchemaField[],
  after: readonly SchemaField[],
  document: string,
): WorkflowChange[] {
  return pairById(before, after).flatMap(({ was, is }): WorkflowChange[] => {
    if (!was) return is ? [{ kind: "fieldAdded", item: is.name, document }] : [];
    if (!is) return [{ kind: "fieldRemoved", item: was.name, document }];
    const changes: WorkflowChange[] = [];
    if (was.name !== is.name) {
      changes.push({ kind: "fieldRenamed", item: is.name, before: was.name, document });
    }
    if (!dequal({ ...was, name: "" }, { ...is, name: "" })) {
      changes.push({ kind: "fieldChanged", item: is.name, document });
    }
    return changes;
  });
}

function documentChanges(before: DocumentDef[], after: DocumentDef[]): WorkflowChange[] {
  return pairById(before, after).flatMap(({ was, is }): WorkflowChange[] => {
    if (!was) return is ? [{ kind: "documentAdded", item: is.documentType }] : [];
    if (!is) return [{ kind: "documentRemoved", item: was.documentType }];
    const item = is.documentType;
    const changes: WorkflowChange[] = [];
    if (was.documentType !== item) {
      changes.push({ kind: "documentRenamed", item, before: was.documentType });
    }
    const settings = (doc: DocumentDef) => ({ ...doc, documentType: "", schema: [] });
    if (!dequal(settings(was), settings(is))) changes.push({ kind: "documentChanged", item });
    return [...changes, ...fieldChanges(was.schema, is.schema, item)];
  });
}

/** What publishing `after` would change in `before`, in the order the builder shows it. */
export function workflowChanges(before: Content, after: Content): WorkflowChange[] {
  // A rule that follows a renamed field has not changed.
  const rules = followRenames(before.rules, before.documents, after.documents);
  return [
    ...(before.name === after.name ? [] : [{ kind: "workflowRenamed" as const, item: after.name }]),
    ...documentChanges(before.documents, after.documents),
    ...pairById(rules, after.rules).flatMap(({ was, is }): WorkflowChange[] => {
      if (!was) return is ? [{ kind: "ruleAdded", item: is.name }] : [];
      if (!is) return [{ kind: "ruleRemoved", item: was.name }];
      const changes: WorkflowChange[] = [];
      if (was.name !== is.name) {
        changes.push({ kind: "ruleRenamed", item: is.name, before: was.name });
      }
      if (!dequal({ ...was, name: "" }, { ...is, name: "" })) {
        changes.push({ kind: "ruleChanged", item: is.name });
      }
      return changes;
    }),
    ...(before.alwaysApprove === after.alwaysApprove
      ? []
      : [
          {
            kind: after.alwaysApprove
              ? ("approvalAlways" as const)
              : ("approvalWhenNeeded" as const),
            item: "",
          },
        ]),
  ];
}
