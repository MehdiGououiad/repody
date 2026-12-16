/** Ready-made workflows a client starts from: the fields most documents of the kind print, with
 * the checks that catch a wrong amount. The fields and their hints are those measured in
 * `benchmarks/idp/workflows`, in the reader's language. */

import { aggregate, fieldRef, literal } from "@/lib/rules/conditions";
import type { DocumentDef, RuleCondition, SchemaField, Workflow, WorkflowRule } from "@/lib/types";
import { shortId } from "@/lib/utils";
import { newDocument, newSchemaField, newWorkflow } from "./new-items";

export const TEMPLATE_IDS = ["invoice", "payslip", "bankStatement"] as const;
export type TemplateId = (typeof TEMPLATE_IDS)[number];

/** A name or a hint, in English and in French. */
type Text = readonly [en: string, fr: string];
type Field = readonly [name: Text, type: string, hint: Text, children?: readonly Field[]];
type Check = {
  name: Text;
  tolerance?: string;
  conditions: (name: (text: Text) => string) => Omit<RuleCondition, "id">[];
};
type Template = {
  kind: DocumentDef["expectedKind"];
  name: Text;
  notes: Text;
  fields: readonly Field[];
  checks: readonly Check[];
};

const same = (text: string): Text => [text, text];
const F = {
  subtotal: ["Subtotal", "Total HT"],
  tax: ["Tax", "TVA"],
  total: ["Total", "Total TTC"],
  gross: ["Gross pay", "Salaire brut"],
  net: ["Net pay", "Net à payer"],
  totalDebits: ["Total debits", "Total débits"],
  totalCredits: ["Total credits", "Total crédits"],
  transactions: ["Transactions", "Opérations"],
  debit: ["Debit", "Débit"],
  credit: ["Credit", "Crédit"],
} as const satisfies Record<string, Text>;

const TEMPLATES: Record<TemplateId, Template> = {
  invoice: {
    kind: "invoice",
    name: ["Invoice", "Facture"],
    notes: [
      "An invoice (facture, فاتورة) in French, Arabic or English.",
      "Une facture (invoice, فاتورة) en français, en arabe ou en anglais.",
    ],
    fields: [
      [
        ["Invoice number", "Numéro de facture"],
        "verbatim-string",
        ["The invoice number as printed", "Le numéro de facture tel qu'imprimé"],
      ],
      [
        ["Issue date", "Date de facture"],
        "date",
        ["The date the invoice was issued", "La date d'émission de la facture"],
      ],
      [
        ["Due date", "Date d'échéance"],
        "date",
        ["The payment due date, if printed", "La date limite de paiement, si elle est imprimée"],
      ],
      [
        ["Seller", "Fournisseur"],
        "verbatim-string",
        [
          "The name of the company that issued the invoice",
          "Le nom de l'entreprise qui a émis la facture",
        ],
      ],
      [
        ["Seller tax ID", "Identifiant fiscal du fournisseur"],
        "verbatim-string",
        [
          "The seller's VAT number or tax identifier (TVA intracommunautaire, ICE, tax registration number), not the SIRET",
          "Le numéro de TVA ou l'identifiant fiscal du fournisseur (TVA intracommunautaire, ICE, IF), pas le SIRET",
        ],
      ],
      [
        ["Seller IBAN", "IBAN du fournisseur"],
        "iban",
        [
          "The seller's IBAN for payment, if printed",
          "L'IBAN du fournisseur pour le paiement, s'il est imprimé",
        ],
      ],
      [
        ["Customer", "Client"],
        "verbatim-string",
        ["The name of the customer being invoiced", "Le nom du client facturé"],
      ],
      [["Currency", "Devise"], "currency", ["The invoice currency", "La devise de la facture"]],
      [
        F.subtotal,
        "number",
        ["The total before tax (Total HT, subtotal)", "Le total hors taxes (Total HT)"],
      ],
      [F.tax, "number", ["The total tax amount (TVA, VAT)", "Le montant total de la TVA"]],
      [
        F.total,
        "number",
        [
          "The total to pay, tax included (Total TTC, grand total)",
          "Le total à payer, taxes comprises (Total TTC)",
        ],
      ],
      [
        ["Lines", "Lignes"],
        "object-array",
        ["Every invoice line, in order", "Toutes les lignes de la facture, dans l'ordre"],
        [
          [["Description", "Désignation"], "verbatim-string", same("")],
          [["Quantity", "Quantité"], "number", same("")],
          [["Unit price", "Prix unitaire"], "number", ["Price of one unit", "Le prix d'une unité"]],
          [["Line total", "Montant"], "number", ["The line's amount", "Le montant de la ligne"]],
        ],
      ],
    ],
    checks: [
      {
        name: ["Subtotal + tax = total", "Total HT + TVA = Total TTC"],
        tolerance: "0.05",
        conditions: (name) => [
          {
            left: {
              kind: "arithmetic",
              op: "+",
              left: fieldRef(name(F.subtotal)),
              right: fieldRef(name(F.tax)),
            },
            operator: "==",
            right: fieldRef(name(F.total)),
          },
        ],
      },
    ],
  },
  payslip: {
    kind: "payslip",
    name: ["Payslip", "Bulletin de paie"],
    notes: ["A payslip (bulletin de paie).", "Un bulletin de paie (payslip)."],
    fields: [
      [
        ["Employer", "Employeur"],
        "verbatim-string",
        ["The employer's name", "Le nom de l'employeur"],
      ],
      [
        ["Employee", "Salarié"],
        "verbatim-string",
        ["The employee's full name", "Le nom complet du salarié"],
      ],
      [
        ["Employee ID", "Matricule"],
        "verbatim-string",
        ["The employee identifier", "L'identifiant du salarié"],
      ],
      [
        ["Period start", "Début de période"],
        "date",
        ["First day of the pay period", "Le premier jour de la période de paie"],
      ],
      [
        ["Period end", "Fin de période"],
        "date",
        ["Last day of the pay period", "Le dernier jour de la période de paie"],
      ],
      [F.gross, "number", ["Gross pay for this period", "Le salaire brut de la période"]],
      [F.net, "number", ["Net pay for this period", "Le net à payer de la période"]],
    ],
    checks: [
      {
        name: ["Net pay is not above gross pay", "Le net ne dépasse pas le brut"],
        conditions: (name) => [
          { left: fieldRef(name(F.net)), operator: "<=", right: fieldRef(name(F.gross)) },
          { left: fieldRef(name(F.net)), operator: ">", right: literal("0") },
        ],
      },
    ],
  },
  bankStatement: {
    kind: "bank_statement",
    name: ["Bank statement", "Relevé bancaire"],
    notes: [
      "A bank statement (relevé de compte, كشف الحساب), possibly several pages.",
      "Un relevé de compte (bank statement, كشف الحساب), parfois sur plusieurs pages.",
    ],
    fields: [
      [["Bank", "Banque"], "verbatim-string", ["The bank's name", "Le nom de la banque"]],
      [
        ["Account holder", "Titulaire"],
        "verbatim-string",
        ["The account holder's name", "Le nom du titulaire du compte"],
      ],
      [same("IBAN"), "iban", ["The account IBAN", "L'IBAN du compte"]],
      [
        ["Period start", "Début de période"],
        "date",
        ["First day of the statement period", "Le premier jour de la période du relevé"],
      ],
      [
        ["Period end", "Fin de période"],
        "date",
        ["Last day of the statement period", "Le dernier jour de la période du relevé"],
      ],
      [
        ["Opening balance", "Solde initial"],
        "number",
        ["Balance at the start of the period", "Le solde au début de la période"],
      ],
      [
        ["Closing balance", "Solde final"],
        "number",
        ["Balance at the end of the period", "Le solde à la fin de la période"],
      ],
      [
        F.totalDebits,
        "number",
        ["Sum of all debits in the period", "Le total des débits de la période"],
      ],
      [
        F.totalCredits,
        "number",
        ["Sum of all credits in the period", "Le total des crédits de la période"],
      ],
      [
        F.transactions,
        "object-array",
        [
          "Every transaction line, in the printed order",
          "Toutes les lignes d'opération, dans l'ordre imprimé",
        ],
        [
          [["Date", "Date"], "date", ["The transaction's date", "La date de l'opération"]],
          [
            ["Label", "Libellé"],
            "verbatim-string",
            ["The transaction's description", "Le libellé de l'opération"],
          ],
          [
            F.debit,
            "number",
            [
              "Amount taken out (débit, مدين), else null",
              "Le montant sorti (débit, مدين), sinon null",
            ],
          ],
          [
            F.credit,
            "number",
            [
              "Amount paid in (crédit, دائن), else null",
              "Le montant reçu (crédit, دائن), sinon null",
            ],
          ],
        ],
      ],
    ],
    checks: (
      [
        [["Debits add up", "Les débits sont justes"], F.debit, F.totalDebits],
        [["Credits add up", "Les crédits sont justes"], F.credit, F.totalCredits],
      ] as const
    ).map(([name, column, total]) => ({
      name,
      tolerance: "0.01",
      conditions: (local) => [
        {
          left: { ...aggregate(local(F.transactions)), column: local(column) },
          operator: "==",
          right: fieldRef(local(total)),
        },
      ],
    })),
  },
};

export function isTemplateId(value: unknown): value is TemplateId {
  return TEMPLATE_IDS.some((id) => id === value);
}

/** A new workflow holding the template's document and checks, ready to edit. */
export function workflowFromTemplate(id: TemplateId, locale: string): Workflow {
  const local = (text: Text) => text[locale === "fr" ? 1 : 0];
  const field = ([name, templateType, hint, children = []]: Field): SchemaField =>
    newSchemaField({
      name: local(name),
      templateType,
      description: local(hint),
      children: children.map(field),
    });
  const template = TEMPLATES[id];
  const document = {
    ...newDocument(),
    documentType: local(template.name),
    expectedKind: template.kind,
    extractionInstructions: local(template.notes),
    schema: template.fields.map(field),
  };
  return {
    ...newWorkflow(),
    name: local(template.name),
    documents: [document],
    rules: template.checks.map(({ name, tolerance, conditions }): WorkflowRule => ({
      id: `r${shortId()}`,
      name: local(name),
      scope: "intra",
      appliesTo: [document.id],
      severity: "flag",
      conditions: conditions(local).map((condition) => ({ id: shortId(), ...condition })),
      ...(tolerance && { tolerance: { abs: tolerance } }),
    })),
  };
}
