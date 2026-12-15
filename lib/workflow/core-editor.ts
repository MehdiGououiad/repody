import type {
  Aggregate as CoreAggregate,
  Arithmetic as CoreArithmetic,
  FieldRef as CoreFieldRef,
  LiteralValue as CoreLiteralValue,
  RuleOutput,
} from "@/lib/api/generated/core/model";
import { today } from "@/lib/rules/conditions";
import type {
  Aggregate,
  Arithmetic,
  CoreWorkflow,
  FieldRef,
  LiteralValue,
  RuleCondition,
  Workflow,
  WorkflowRule,
} from "@/lib/types";

function toFieldRef(raw: CoreFieldRef): FieldRef {
  return { kind: "field", field: raw.field ?? "" };
}

function toLiteral(raw: CoreLiteralValue): LiteralValue {
  return { kind: "literal", value: raw.value ?? "" };
}

function toAggregate(raw: CoreAggregate): Aggregate {
  return {
    kind: "aggregate",
    fn: raw.fn ?? "sum_rows",
    table: raw.table ?? "",
    column: raw.column ?? "",
    filterColumn: raw.filterColumn ?? "",
    filterContains: raw.filterContains ?? "",
  };
}

function toArithmetic(raw: CoreArithmetic): Arithmetic | null {
  if (!raw.left || !raw.right) return null;
  return {
    kind: "arithmetic",
    op: raw.op ?? "+",
    left: toFieldRef(raw.left),
    right: toFieldRef(raw.right),
  };
}

function editableRule(rule: RuleOutput): WorkflowRule | null {
  if (rule.each != null || rule.tolerance != null || rule.version != null) return null;
  const conditions: RuleCondition[] = [];
  for (const condition of rule.conditions ?? []) {
    if (!("operator" in condition) || condition.tolerance != null) return null;
    const { id = "", operator = "==", left, right } = condition;
    if (!left) return null;
    let editLeft: RuleCondition["left"] | null = null;
    if (left.kind === "field") editLeft = toFieldRef(left);
    else if (left.kind === "aggregate") editLeft = toAggregate(left);
    else if (left.kind === "arithmetic") editLeft = toArithmetic(left);
    if (!editLeft) return null;

    let editRight: RuleCondition["right"] = null;
    if (right != null) {
      if (right.kind === "field") editRight = toFieldRef(right);
      else if (right.kind === "literal") editRight = toLiteral(right);
      else if (right.kind === "today") editRight = today();
      else return null;
    }
    conditions.push({ id, operator, left: editLeft, right: editRight });
  }
  return {
    id: rule.id,
    name: rule.name ?? "",
    severity: rule.severity ?? "reject",
    scope: rule.scope ?? "intra",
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
    id: workflow.id,
    name: workflow.name,
    documents: workflow.definition.documents?.length
      ? workflow.definition.documents
      : defaults.documents,
    rules,
    revision: workflow.revision,
    publishedVersion: workflow.published_version,
    locale: workflow.definition.locale,
    timezone: workflow.definition.timezone,
  };
}
