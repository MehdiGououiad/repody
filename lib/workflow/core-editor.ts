import type { components } from "@/lib/api/generated/core-schema";
import type { RuleCondition, Workflow, WorkflowRule } from "@/lib/types";

type CoreSchemas = components["schemas"];
export type CoreWorkflow = CoreSchemas["WorkflowResponse"];
export type CoreWorkflowSummary = CoreSchemas["WorkflowSummary"];
export type CoreEditorSession = {
  revision: number | null;
  publishedVersion: number | null;
  canEdit: boolean;
  locale?: string | null;
  timezone?: string | null;
};
export type CoreWorkflowDefinition = CoreSchemas["WorkflowDefinition-Input"];

function editableRule(rule: CoreSchemas["Rule-Output"]): WorkflowRule | null {
  if (rule.each != null || rule.tolerance != null || rule.version != null) return null;
  const conditions: RuleCondition[] = [];
  for (const condition of rule.conditions ?? []) {
    if (!("operator" in condition) || condition.tolerance != null) return null;
    const { id, operator, left, right } = condition;
    if (!left || (right != null && right.kind !== "field" && right.kind !== "literal")) {
      return null;
    }
    let editLeft: RuleCondition["left"];
    if (left.kind === "field" || left.kind === "aggregate") editLeft = left;
    else if (left.kind === "arithmetic" && left.left && left.right) {
      editLeft = { ...left, left: left.left, right: left.right };
    } else return null;
    conditions.push({ id, operator, left: editLeft, right: right ?? null });
  }
  return {
    id: rule.id,
    name: rule.name,
    severity: rule.severity,
    scope: rule.scope,
    appliesTo: rule.appliesTo ?? [],
    conditions,
  };
}

export function workflowForEditor(workflow: CoreWorkflow, defaults: Workflow): Workflow | null {
  const rules: WorkflowRule[] = [];
  for (const rule of workflow.definition.rules ?? []) {
    const editable = editableRule(rule);
    if (!editable) return null;
    rules.push(editable);
  }
  return {
    ...defaults,
    id: workflow.id,
    name: workflow.name,
    documents: workflow.definition.documents?.length
      ? workflow.definition.documents
      : defaults.documents,
    rules,
    status: workflow.published_version ? "active" : "draft",
  };
}
