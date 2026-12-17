import { describe, expect, test } from "bun:test";
import { createTranslator } from "next-intl";
import { ProblemDetailsCode } from "@/lib/api/generated/core/model";
import en from "@/messages/en.json";
import fr from "@/messages/fr.json";

function texts(node: object, path = ""): [string, string][] {
  return Object.entries(node).flatMap(([key, value]) =>
    typeof value === "string"
      ? [[`${path}${key}`, value] as [string, string]]
      : texts(value as object, `${path}${key}.`),
  );
}

describe("messages", () => {
  test("no letter was lost to a wrong file encoding", () => {
    // An accent or an apostrophe saved in the wrong encoding became a "?" inside a word.
    const broken = [...texts(en), ...texts(fr)].filter(([, text]) => /\p{L}\?\p{L}|�/u.test(text));
    expect(broken).toEqual([]);
  });

  test("every error code of Core has its text in both languages", () => {
    for (const code of Object.values(ProblemDetailsCode)) {
      expect(Object.keys(en.errors)).toContain(code);
      expect(Object.keys(fr.errors)).toContain(code);
    }
    const t = createTranslator({ locale: "fr", messages: fr, namespace: "errors" });
    expect(t("not_enough_credits", { needed: 3, available: 0 })).toBe(
      "Il faut 3 crédits\u00a0; aucun n’est disponible.",
    );
  });

  test("French punctuation never starts a line: its space does not break", () => {
    expect(JSON.stringify(fr).match(/[^\s":{,] [:;?!»]|« /g)).toBeNull();
  });
});
