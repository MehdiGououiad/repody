import { conditionFields } from "@/lib/rules/conditions";
import { ruleDocuments } from "@/lib/rules/document-fields";
import { fieldKey } from "@/lib/rules/field-key";
import type { Aggregate, DocumentDef, RuleCondition, SchemaField, WorkflowRule } from "@/lib/types";

type Field = { doc: DocumentDef; path: string; columns: Map<string, string> };

/** Every field a rule can name, by its ID: a rename keeps the ID. */
function fieldsById(documents: DocumentDef[]): Map<string, Field> {
  const found = new Map<string, Field>();
  const add = (doc: DocumentDef, field: SchemaField, path: string) =>
    found.set(`${doc.id}/${field.id}`, {
      doc,
      path,
      columns: new Map(field.children.map((child) => [child.id, child.name])),
    });
  for (const doc of documents) {
    for (const field of doc.schema) {
      add(doc, field, field.name);
      if (field.templateType === "object") {
        for (const child of field.children) add(doc, child, `${field.name}.${child.name}`);
      }
    }
  }
  return found;
}

const isNamed = (path: string) => path.split(".").every((part) => part.trim());

/**
 * The rules, written for the documents as they were `before`, with the names the fields have
 * `after`. A field being renamed (its name is empty for now) keeps its old name in the rules.
 */
export function followRenames(
  rules: WorkflowRule[],
  before: DocumentDef[],
  after: DocumentDef[],
): WorkflowRule[] {
  if (before === after) return rules;
  const now = fieldsById(after);
  const pairs = [...fieldsById(before)].flatMap(([id, old]) => {
    const current = now.get(id);
    return current && isNamed(current.path) ? [{ old, current }] : [];
  });

  return rules.map((rule) => {
    const inRule = new Set(ruleDocuments(before, rule.appliesTo).map((doc) => doc.id));
    const find = (name: string) => {
      const key = fieldKey(name);
      if (!key) return undefined;
      for (const pair of pairs) {
        if (!inRule.has(pair.old.doc.id)) continue;
        const { documentType } = pair.old.doc;
        if (key === fieldKey(`${documentType}.${pair.old.path}`)) {
          const type = pair.current.doc.documentType;
          return { ...pair, name: type.trim() ? `${type}.${pair.current.path}` : name };
        }
      }
      const bare = pairs.filter(
        (pair) => inRule.has(pair.old.doc.id) && key === fieldKey(pair.old.path),
      );
      const [only] = bare;
      return bare.length === 1 && only ? { ...only, name: only.current.path } : undefined;
    };
    const rename = (name: string) => {
      const found = find(name);
      return found && fieldKey(found.name) !== fieldKey(name) ? found.name : name;
    };
    const renameTable = (value: Aggregate): Aggregate => {
      const table = find(value.table);
      const column = (name: string) => {
        const id = [...(table?.old.columns ?? [])].find(
          ([, old]) => fieldKey(old) === fieldKey(name),
        )?.[0];
        return (name.trim() && id && table?.current.columns.get(id)?.trim()) || name;
      };
      return {
        ...value,
        table: rename(value.table),
        column: column(value.column),
        filterColumn: column(value.filterColumn),
      };
    };
    const conditions = rule.conditions.map((condition): RuleCondition => {
      const { left, right } = condition;
      const newRight =
        right?.kind === "field"
          ? { ...right, field: rename(right.field) }
          : right?.kind === "aggregate"
            ? renameTable(right)
            : right;
      if (left.kind === "field") {
        return { ...condition, left: { ...left, field: rename(left.field) }, right: newRight };
      }
      if (left.kind === "arithmetic") {
        const [a, b] = [left.left, left.right];
        return {
          ...condition,
          left: {
            ...left,
            left: { ...a, field: rename(a.field) },
            right: { ...b, field: rename(b.field) },
          },
          right: newRight,
        };
      }
      return { ...condition, left: renameTable(left), right: newRight };
    });
    return { ...rule, conditions };
  });
}

/** The first rule that reads a field the documents no longer have. */
export function missingReference(
  rules: WorkflowRule[],
  documents: DocumentDef[],
): { rule: WorkflowRule; field: string } | null {
  for (const rule of rules) {
    const allowed = ruleDocuments(documents, rule.appliesTo);
    const keys = new Set(
      [...fieldsById(allowed).values()].flatMap(({ doc, path }) => [
        fieldKey(path),
        fieldKey(`${doc.documentType}.${path}`),
      ]),
    );
    const field = rule.conditions
      .flatMap(conditionFields)
      .find((name) => !keys.has(fieldKey(name)));
    if (field) return { rule, field };
  }
  return null;
}
