import { describe, expect, test } from "bun:test";
import { globSync, readFileSync } from "node:fs";
import { createTranslator } from "next-intl";
import en from "@/messages/en.json";
import fr from "@/messages/fr.json";
import { findingFact, findingText } from "./finding-text";
import type { FraudFinding } from "@/lib/api/generated/core/model";

function finding(code: string, evidence_data: FraudFinding["evidence_data"] = null): FraudFinding {
  return {
    detector: "test",
    code,
    severity: "high",
    title: "Engine title",
    detail: "Engine detail",
    evidence_data,
    page: null,
    bbox: null,
    source_artifact_id: null,
    signal_class: "hard",
    signal_family: "test",
    confidence: 0.9,
    field_path: null,
  };
}

describe("finding text", () => {
  test("a finding reads in the reader's language, with what was found on the page", () => {
    const t = createTranslator({ locale: "fr", messages: fr, namespace: "fraud" });
    const shown = findingText(
      t as unknown as Parameters<typeof findingText>[0],
      finding("PDF_REVISION_AMOUNT_ALTERED", {
        text_diffs: [
          { before: "mars", after: "avril", amount_or_id: false },
          { before: "1 200,00", after: "9 200,00", amount_or_id: true },
        ],
      }),
    );
    expect(shown.title).toBe("Un montant ou un numéro a été modifié");
    expect(shown.fact).toBe("Avant\u00a0: 1 200,00. Maintenant\u00a0: 9 200,00.");
  });

  test("a code the app does not know keeps the engine's words", () => {
    const t = createTranslator({ locale: "en", messages: en, namespace: "fraud" });
    expect(
      findingText(t as unknown as Parameters<typeof findingText>[0], finding("SOMETHING_NEW")),
    ).toEqual({ title: "Engine title", meaning: "Engine detail", fact: null });
  });

  test("the fact comes from the evidence each check stores", () => {
    expect(findingFact(finding("X", { text_diffs: [{ before: "", after: "new" }] }))).toEqual({
      key: "added",
      value: "new",
    });
    expect(findingFact(finding("X", { examples: [{ covered_text: "500,00" }] }))).toEqual({
      key: "covered",
      value: "500,00",
    });
    expect(findingFact(finding("X", { mismatches: [{ xml_value: "120.00" }] }))).toEqual({
      key: "notOnPage",
      value: "120.00",
    });
    expect(findingFact(finding("X", { matched_tools: ["gimp", "krita"] }))).toEqual({
      key: "program",
      value: "gimp, krita",
    });
    expect(findingFact(finding("X", { text_diffs: "unexpected" }))).toBeNull();
    expect(findingFact(finding("X"))).toBeNull();
  });

  test("every code the engine can report has its own words", () => {
    const codes = new Set<string>();
    for (const path of globSync("services/fraud/src/**/*.py")) {
      const source = readFileSync(path, "utf8");
      for (const [, code] of source.matchAll(
        /"((?:PDF|IMAGE|C2PA|BARCODE|MRZ|FILE|INCOMPLETE)_[A-Z0-9_]+)"/g,
      )) {
        if (code) codes.add(code);
      }
    }
    expect(codes.size).toBeGreaterThan(30);
    expect([...codes].filter((code) => !(code in en.fraud.findings))).toEqual([]);
    expect([...codes].filter((code) => !(code in fr.fraud.findings))).toEqual([]);
  });
});
