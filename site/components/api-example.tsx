/** Your installation's Core API host (Helm `ingress.apiHost`): the hosted app has no public API route. */
const ENDPOINT = "https://$REPODY_HOST/v1";
const NEXT_LINE = " \\";

/** The two calls of the Core Spine REST API and what each returns. */
export function ApiExample({ t }: { t: { send: string; read: string } }) {
  const calls = [
    {
      title: t.send,
      method: "POST",
      code: [
        `curl -X POST "${ENDPOINT}/workflows/wf-3c7a52d0/runs"${NEXT_LINE}`,
        `  -H "Authorization: Bearer $REPODY_TOKEN"${NEXT_LINE}`,
        `  -H "Idempotency-Key: inv-2026-0412"${NEXT_LINE}`,
        `  -F "documents=doc-invoice" -F "files=@facture.pdf"${NEXT_LINE}`,
        `  -F "documents=doc-po" -F "files=@commande.pdf"`,
      ],
      response: [
        "HTTP/1.1 202 Accepted",
        "",
        `{ "id": "pipe-01a1d3", "case_id": "case-9f42b1", "status": "queued" }`,
      ],
    },
    {
      title: t.read,
      method: "GET",
      code: [
        `curl "${ENDPOINT}/pipelines/pipe-01a1d3"${NEXT_LINE}`,
        `  -H "Authorization: Bearer $REPODY_TOKEN"`,
      ],
      response: [
        "HTTP/1.1 200 OK",
        "",
        "{",
        `  "id": "pipe-01a1d3",`,
        `  "case_id": "case-9f42b1",`,
        `  "status": "waiting_approval",`,
        `  "stage_results": [`,
        `    {`,
        `      "stage_kind": "published_idp_workflow",`,
        `      "status": "warning",`,
        `      "requires_four_eyes": true`,
        "    }",
        "  ]",
        "}",
      ],
    },
  ];
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      {calls.map((call, i) => (
        <figure
          key={call.method}
          className="flex min-w-0 flex-col overflow-hidden rounded-xl bg-panel shadow-[0_0_0_1px_var(--line)]"
        >
          <figcaption className="flex items-center gap-3 border-b border-line px-4 py-2.5 text-sm">
            <span className="flex size-5 items-center justify-center rounded-full bg-selected text-xs font-semibold tabular-nums text-ink-2">
              {i + 1}
            </span>
            <span className="font-medium text-ink">{call.title}</span>
            <span className="ms-auto rounded bg-accent-wash px-1.5 py-0.5 font-mono text-xs text-accent-ink">
              {call.method}
            </span>
          </figcaption>
          <pre className="whitespace-pre-wrap px-4 py-4 [overflow-wrap:anywhere] font-mono text-[0.8125rem] leading-relaxed text-ink">
            {call.code.join("\n")}
          </pre>
          <pre className="mt-auto overflow-x-auto border-t border-line bg-canvas px-4 py-4 font-mono text-[0.8125rem] leading-relaxed text-ink-3">
            {call.response.join("\n")}
          </pre>
        </figure>
      ))}
    </div>
  );
}
