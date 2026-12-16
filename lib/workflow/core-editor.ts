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
  if (rule.each != null || rule.tolerance?.rel != null || rule.version != null) return null;
  const conditions: RuleCondition[] = [];
  for (const condition of rule.conditions ?? []) {
    const sameAccount = "normaliser" in condition && condition.normaliser === "iban";
    const operator = "operator" in condition && !condition.tolerance ? condition.operator : null;
    if (!sameAccount && operator === null) return null;
    if (!("left" in condition)) return null;
    const { id = "", left, right } = condition;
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
      else if (right.kind === "aggregate") editRight = toAggregate(right);
      else return null;
    }
    conditions.push(
      sameAccount
        ? { id, kind: "text_equals", normaliser: "iban", left: editLeft, right: editRight }
        : { id, operator: operator ?? "==", left: editLeft, right: editRight },
    );
  }
  return {
    id: rule.id,
    name: rule.name ?? "",
    severity: rule.severity ?? "reject",
    scope: rule.scope ?? "intra",
    appliesTo: rule.appliesTo ?? [],
    conditions,
    ...(rule.tolerance?.abs != null && { tolerance: { abs: String(rule.tolerance.abs) } }),
  };
}

/** The rules as the builder edits them, or null when one uses what the builder cannot show. */
export function rulesForEditor(definition: CoreWorkflow["definition"]): WorkflowRule[] | null {
  const rules: WorkflowRule[] = [];
  for (const rule of definition.rules ?? []) {
    const editable = editableRule(rule);
    if (!editable) return null;
    rules.push(editable);
  }
  return rules;
}

export function workflowForEditor(workflow: CoreWorkflow, defaults: Workflow): Workflow | null {
  const rules = rulesForEditor(workflow.definition);
  if (!rules) return null;
  return {
    id: workflow.id,
    name: workflow.name,
    documents: workflow.definition.documents?.length
      ? workflow.definition.documents
      : defaults.documents,
    rules,
    revision: workflow.revision,
    publishedVersion: workflow.published_version,
    unpublishedChanges: workflow.unpublished_changes ?? false,
    locale: workflow.definition.locale,
    timezone: workflow.definition.timezone,
  };
}
