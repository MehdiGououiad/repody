import { describe, expect, it } from "bun:test";
import { conditionFields, isComplete } from "@/lib/rules/conditions";
import { catalog } from "@/lib/catalog";
import { fieldOptions, tableOptions, typeOf } from "@/lib/rules/document-fields";
import { isSameAccount, operatorsFor } from "@/lib/rules/operators";
import { TEMPLATE_IDS, workflowFromTemplate } from "./templates";

describe("ready-made workflows", () => {
  for (const id of TEMPLATE_IDS) {
    for (const locale of ["en", "fr"]) {
      it(`${id} (${locale}) has rules the builder accepts, on fields it declares`, () => {
        const { name, documents, rules } = workflowFromTemplate(id, locale);
        expect(name).not.toBe("");
        const fields = fieldOptions(documents, []);
        const tables = tableOptions(documents, [], catalog);
        expect(new Set(fields.map((field) => field.name)).size).toBe(fields.length);
        expect(rules.length).toBeGreaterThan(0);
        for (const condition of rules.flatMap((rule) => rule.conditions)) {
          expect(isComplete(condition)).toBe(true);
          for (const field of conditionFields(condition)) {
            expect(typeOf(field, fields)).toBeDefined();
          }
          const { left, right } = condition;
          for (const side of [left, right]) {
            if (side?.kind !== "aggregate") continue;
            const table = tables.find((option) => option.name === side.table);
            expect(table?.columns.map((column) => column.name)).toContain(side.column);
          }
          const type = left.kind === "field" ? typeOf(left.field, fields) : "number";
          if (isSameAccount(condition)) throw new Error("No template compares accounts.");
          expect(operatorsFor(type, catalog).map((op) => op.value)).toContain(condition.operator);
        }
      });
    }
  }
});
