import { describe, expect, test } from "bun:test";
import type { PipelineRunResponse } from "@/lib/api/generated/core/model";
import {
  draftCorrections,
  EMPTY_DRAFT,
  fieldsByPath,
  pathWords,
  templateField,
  typeValue,
  undoCorrection,
  type ReviewDraft,
} from "./review-draft";

const lines = "extracted_data.facture_1.lignes";
const payload = {
  extracted_data: {
    facture_1: {
      total: 120.5,
      "vendeur.nom": "Atlas",
      tags: null,
      lignes: [
        { designation: "Transport", montant: 100 },
        { designation: "Port", montant: 20.5 },
      ],
    },
  },
};
const fields = fieldsByPath(payload);
const corrections = (draft: ReviewDraft) =>
  draftCorrections(draft, fields, (path) => path.endsWith(".tags"));

describe("a review's draft", () => {
  test("sends what was typed, for Core to read with the template's type", () => {
    const path = "extracted_data.facture_1.total";
    const draft = typeValue(EMPTY_DRAFT, path, "1 250,00", 120.5);
    expect(corrections(draft)).toEqual([
      { path, before: 120.5, after: "1 250,00", lines: false, reason: null },
    ]);
  });

  test("typing the value that was read takes the correction back", () => {
    const path = "extracted_data.facture_1.total";
    const draft = typeValue(EMPTY_DRAFT, path, "130", 120.5);
    expect(typeValue(draft, path, " 120.5 ", 120.5)).toEqual(EMPTY_DRAFT);
    expect(typeValue(EMPTY_DRAFT, "extracted_data.facture_1.tags", "", null)).toEqual(EMPTY_DRAFT);
  });

  test("splits a list of texts", () => {
    const path = "extracted_data.facture_1.tags";
    const [found] = corrections(typeValue(EMPTY_DRAFT, path, "urgent; export", null));
    expect(found?.after).toEqual(["urgent", "export"]);
  });

  test("sends the whole table when lines come or go, with the cells typed in it", () => {
    let draft = typeValue(EMPTY_DRAFT, `${lines}.1.montant`, "25", 20.5);
    draft = { ...draft, removed: [`${lines}.0`], added: { [lines]: 2 } };
    draft = typeValue(draft, `${lines}.2.designation`, "Emballage", null);
    expect(corrections(draft)).toEqual([
      {
        path: lines,
        before: payload.extracted_data.facture_1.lignes,
        after: [{ designation: "Port", montant: "25" }, { designation: "Emballage" }],
        lines: true,
        reason: null,
      },
    ]);
    expect(payload.extracted_data.facture_1.lignes).toHaveLength(2);
  });

  test("a line added and left empty is no correction", () => {
    expect(corrections({ ...EMPTY_DRAFT, added: { [lines]: 1 } })).toEqual([]);
  });

  test("undoing the lines of a table forgets its cells and keeps the other values", () => {
    let draft = typeValue(EMPTY_DRAFT, `${lines}.0.montant`, "1", 100);
    draft = typeValue(draft, "extracted_data.facture_1.total", "2", 120.5);
    draft = { ...draft, removed: [`${lines}.1`], added: { [lines]: 1 } };
    const left = corrections(draft)
      .filter((item) => item.lines)
      .reduce(undoCorrection, draft);
    expect(corrections(left).map(({ path }) => path)).toEqual(["extracted_data.facture_1.total"]);
  });
});

test("a path reads as words", () => {
  const line = (number: number) => `ligne ${number}`;
  expect(pathWords(`${lines}.1.prix_unitaire`, line)).toBe("Lignes · ligne 2 · prix unitaire");
  expect(pathWords("amount", line)).toBe("Amount");
});

test("finds the template field of a value, grouped or in a table", () => {
  const field = (name: string, templateType: string, children: unknown[] = []) => ({
    id: name,
    name,
    description: "",
    templateType,
    enumValues: [],
    children,
    required: false,
  });
  const run = {
    stages: [
      {
        kind: "idp_documents",
        documents: [
          {
            artifact_id: "a",
            template: {
              schema: [
                field("total", "number"),
                field("vendeur", "object", [field("nom", "string")]),
                field("tags", "string-list"),
                field("lignes", "object-array", [field("montant", "number")]),
              ],
            },
          },
        ],
      },
      { kind: "four_eyes_gate" },
    ],
  } as unknown as PipelineRunResponse;
  const type = (name: string) => templateField(run, `extracted_data.facture_1.${name}`)?.type;
  expect(type("total")).toBe("number");
  expect(type("vendeur.nom")).toBe("string");
  expect(type("tags")).toBe("string-list");
  expect(type("tags.0")).toBe("string");
  expect(type("lignes")).toBe("object-array");
  expect(type("lignes.3.montant")).toBe("number");
  expect(type("autre")).toBeUndefined();
  expect(templateField(run, "amount")).toBeUndefined();
});
