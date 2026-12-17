import type { PipelineRunResponse, SchemaFieldOutput } from "@/lib/api/generated/core/model";
import {
  correctionValue,
  flattenPayload,
  formatFieldValue,
  splitDocumentPath,
  type FlattenedField,
} from "./helpers";

/** What a reviewer changed and has not sent yet. */
export type ReviewDraft = {
  /** The text typed for a value, by its path. */
  values: Readonly<Record<string, string>>;
  /** The reason written for a correction, by its path, when the usual one does not fit. */
  reasons: Readonly<Record<string, string>>;
  /** The lines taken out of a table, by their path. */
  removed: readonly string[];
  /** How many lines were added at the end of a table, by its path. */
  added: Readonly<Record<string, number>>;
};

export const EMPTY_DRAFT: ReviewDraft = { values: {}, reasons: {}, removed: [], added: {} };

export type Correction = {
  path: string;
  before: unknown;
  after: unknown;
  /** The lines of a table changed, not one value of it. */
  lines: boolean;
  reason: string | null;
};

/** A value as its input shows it: nothing when there is none. */
export function editableText(value: unknown): string {
  return value === null || value === undefined ? "" : formatFieldValue(value);
}

function parentList(path: string) {
  return path.slice(0, path.lastIndexOf("."));
}

function without<T>(record: Readonly<Record<string, T>>, gone: (path: string) => boolean) {
  return Object.fromEntries(Object.entries(record).filter(([path]) => !gone(path)));
}

/** The draft with `text` typed for a value. Typing what was read takes the correction back. */
export function typeValue(
  draft: ReviewDraft,
  path: string,
  text: string,
  before: unknown,
): ReviewDraft {
  if (text.trim() === editableText(before).trim()) {
    const same = (other: string) => other === path;
    return {
      ...draft,
      values: without(draft.values, same),
      reasons: without(draft.reasons, same),
    };
  }
  return { ...draft, values: { ...draft.values, [path]: text } };
}

/** The draft without one correction: a value, or everything done to the lines of a table. */
export function undoCorrection(draft: ReviewDraft, { path, lines }: Correction): ReviewDraft {
  const gone = (other: string) => other === path || (lines && other.startsWith(`${path}.`));
  return {
    values: without(draft.values, gone),
    reasons: without(draft.reasons, gone),
    removed: draft.removed.filter((line) => !gone(line)),
    added: without(draft.added, gone),
  };
}

function setCell(line: Record<string, unknown>, column: string, value: unknown) {
  const parts = column.split(".");
  let target = line;
  for (const part of parts.slice(0, -1)) {
    const next = target[part];
    if (typeof next !== "object" || next === null) return;
    target = next as Record<string, unknown>;
  }
  target[parts.at(-1) ?? column] = value;
}

/** A table with the draft's lines added and taken out, and its typed cells. */
function editedLines(draft: ReviewDraft, path: string, before: readonly unknown[]) {
  const lines = [
    ...structuredClone(before),
    ...Array.from({ length: draft.added[path] ?? 0 }, () => ({})),
  ] as Record<string, unknown>[];
  for (const [cell, text] of Object.entries(draft.values)) {
    if (!cell.startsWith(`${path}.`)) continue;
    const [index = "", ...column] = cell.slice(path.length + 1).split(".");
    const line = lines[Number(index)];
    if (line && column.length > 0) setCell(line, column.join("."), text.trim());
  }
  return lines.filter(
    (line, index) =>
      !draft.removed.includes(`${path}.${index}`) &&
      (index < before.length || Object.values(line).some((cell) => cell !== "")),
  );
}

/**
 * The corrections of a draft, as Core wants them. Core corrects a value that exists: lines that
 * come or go are sent as the whole table, with the cells typed in it.
 */
export function draftCorrections(
  draft: ReviewDraft,
  fields: ReadonlyMap<string, FlattenedField>,
  isList: (path: string) => boolean,
): Correction[] {
  const tables = new Set([
    ...draft.removed.map(parentList),
    ...Object.keys(draft.added).filter((path) => (draft.added[path] ?? 0) > 0),
  ]);
  const inTable = (path: string) => [...tables].some((table) => path.startsWith(`${table}.`));

  const values = Object.entries(draft.values)
    .filter(([path]) => !inTable(path))
    .map(([path, text]) => {
      const before = fields.get(path)?.value ?? null;
      const after =
        isList(path) && !/^\s*\[/.test(text)
          ? text
              .split(/[;\n]/)
              .map((item) => item.trim())
              .filter(Boolean)
          : correctionValue(path, text, before);
      return { path, before, after, lines: false, reason: draft.reasons[path] ?? null };
    });

  const lists = [...tables].flatMap((path) => {
    const value = fields.get(path)?.value;
    const before = Array.isArray(value) ? (value as unknown[]) : [];
    const after = editedLines(draft, path, before);
    // An added line left empty is no change.
    if (JSON.stringify(after) === JSON.stringify(before)) return [];
    const reasons = Object.entries(draft.reasons)
      .filter(([other]) => other === path || other.startsWith(`${path}.`))
      .map(([, reason]) => reason);
    return [{ path, before, after, lines: true, reason: [...new Set(reasons)].join("; ") || null }];
  });
  return [...values, ...lists];
}

/** A correction's path as people read it, inside its document: `Lines · line 3 · Amount`. */
export function pathWords(path: string, line: (number: number) => string): string {
  const { name } = splitDocumentPath(path);
  return name
    .split(".")
    .map((part, index) => {
      if (/^\d+$/.test(part)) return line(Number(part) + 1);
      const words = part.replaceAll("_", " ");
      return index === 0 ? words.charAt(0).toUpperCase() + words.slice(1) : words;
    })
    .join(" · ");
}

type Found = { field: SchemaFieldOutput; type: string };

/** The template field a path leads to. Core's own search (`app/corrections.py`), by the names. */
function findField(
  fields: readonly SchemaFieldOutput[],
  parts: readonly string[],
): Found | undefined {
  for (let width = 1; width <= parts.length; width += 1) {
    const name = parts.slice(0, width).join(".");
    const field = fields.find((item) => item.name === name);
    if (!field) continue;
    const rest = parts.slice(width);
    if (rest.length === 0) return { field, type: field.templateType };
    if (field.templateType === "object") return findField(field.children, rest);
    if (field.templateType === "object-array") return findField(field.children, rest.slice(1));
    const type = field.templateType === "multi-enum" ? "enum" : field.templateType;
    return { field, type: type.replace(/-list$/, "") };
  }
  return undefined;
}

/** The template field an extracted value was read for. */
export function templateField(
  run: Pick<PipelineRunResponse, "stages"> | undefined,
  path: string,
): Found | undefined {
  const { document, name } = splitDocumentPath(path);
  const position = Number(/_(\d+)$/.exec(document ?? "")?.[1]);
  const stage = run?.stages.findLast((item) => "documents" in item);
  if (!stage || !("documents" in stage) || !(position > 0)) return undefined;
  const template = stage.documents[position - 1]?.template;
  return template ? findField(template.schema, name.split(".")) : undefined;
}

/** Whether a value is a list of texts or choices, and not a table. */
export function isPlainList(type: string | undefined) {
  return type === "multi-enum" || Boolean(type?.endsWith("-list"));
}

/** The fields of a payload by their path. */
export function fieldsByPath(payload: unknown) {
  return new Map(flattenPayload(payload).map((field) => [field.path, field]));
}
