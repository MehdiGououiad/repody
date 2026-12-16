import { describe, expect, test } from "bun:test";
import { aggregate, fieldRef, literal } from "@/lib/rules/conditions";
import { followRenames, missingReference } from "@/lib/rules/references";
import type { DocumentDef, WorkflowRule } from "@/lib/types";
import { newCondition, newDocument, newRule, newSchemaField } from "@/lib/workflow/new-items";

const total = newSchemaField({ name: "total", templateType: "number" });
const price = newSchemaField({ name: "price", templateType: "number" });
const lines = newSchemaField({ name: "lines", templateType: "object-array", children: [price] });
const invoice: DocumentDef = {
  ...newDocument(),
  documentType: "Invoice",
  schema: [total, lines],
};
const receipt: DocumentDef = {
  ...newDocument(),
  documentType: "Receipt",
  schema: [newSchemaField({ name: "total", templateType: "number" })],
};

function rule(field: string, appliesTo: string[] = []): WorkflowRule {
  return {
    ...newRule([]),
    appliesTo,
    conditions: [
      {
        ...newCondition(),
        left: { ...aggregate("lines"), column: "price" },
        right: fieldRef(field),
      },
      { ...newCondition(), left: fieldRef(field), right: literal("0") },
    ],
  };
}

const rename = (doc: DocumentDef, id: string, name: string): DocumentDef => ({
  ...doc,
  schema: doc.schema.map((field) => (field.id === id ? { ...field, name } : field)),
});

describe("rules follow the fields they read", () => {
  test("a renamed field, table and column keep their rules", () => {
    const after = {
      ...invoice,
      schema: [
        { ...total, name: "amount due" },
        { ...lines, name: "items", children: [{ ...price, name: "unit price" }] },
      ],
    };
    const [followed] = followRenames([rule("total")], [invoice], [after]);
    expect(followed?.conditions[0]?.left).toMatchObject({ table: "items", column: "unit price" });
    expect(followed?.conditions[0]?.right).toEqual(fieldRef("amount due"));
    expect(followed?.conditions[1]?.left).toEqual(fieldRef("amount due"));
  });

  test("a table added up on the right follows its names too", () => {
    const compared = {
      ...newRule([]),
      conditions: [
        {
          ...newCondition(),
          left: fieldRef("total"),
          right: { ...aggregate("lines"), column: "price" },
        },
      ],
    };
    const after = {
      ...invoice,
      schema: [total, { ...lines, name: "items", children: [{ ...price, name: "unit price" }] }],
    };
    const [followed] = followRenames([compared], [invoice], [after]);
    expect(followed?.conditions[0]?.right).toMatchObject({ table: "items", column: "unit price" });
    expect(missingReference([compared], [after])?.field).toBe("lines");
  });

  test("a name being typed again keeps the old one until it is written", () => {
    const empty = [rename(invoice, total.id, "")];
    const [during] = followRenames([rule("total")], [invoice], empty);
    expect(during?.conditions[1]?.left).toEqual(fieldRef("total"));
    expect(missingReference([rule("total")], empty)?.field).toBe("total");
  });

  test("with several documents, only the renamed document's rules change", () => {
    const before = [invoice, receipt];
    const after = [rename(invoice, total.id, "net"), receipt];
    const read = (field: string, appliesTo?: string[]) =>
      followRenames([rule(field, appliesTo)], before, after)[0]?.conditions[1]?.left;
    expect(read("Invoice.total")).toEqual(fieldRef("Invoice.net"));
    expect(read("Receipt.total")).toEqual(fieldRef("Receipt.total"));
    expect(read("total", [invoice.id])).toEqual(fieldRef("net"));
    const typed = [{ ...invoice, documentType: "Bill" }, receipt];
    expect(followRenames([rule("Invoice.total")], before, typed)[0]?.conditions[1]?.left).toEqual(
      fieldRef("Bill.total"),
    );
  });

  test("a removed field is named with its rule", () => {
    const reading = rule("total");
    expect(missingReference([reading], [invoice])).toBeNull();
    expect(missingReference([reading], [{ ...invoice, schema: [lines] }])).toEqual({
      rule: reading,
      field: "total",
    });
  });
});
