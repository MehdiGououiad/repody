import { getFormatter, getTranslations } from "next-intl/server";
import { Page, Section } from "@/components/layout/page";
import { StatusGlyph } from "@/components/ui/status-glyph";
import { fetchCoreAccess } from "@/lib/api/core-server";
import { hasCore, hasModule, type LicenseStatus } from "@/modules/core/entitlements";
import { fetchEntitlements } from "@/modules/core/server-entitlements";

export async function generateMetadata() {
  return { title: (await getTranslations("nav"))("settings") };
}

function licenseGlyph(status: LicenseStatus) {
  if (status === "active") return "passed" as const;
  if (status === "grace") return "warning" as const;
  return "failed" as const;
}

function Rows({ rows }: { rows: ReadonlyArray<[string, React.ReactNode]> }) {
  return (
    <dl className="divide-y divide-line rounded-lg shadow-panel">
      {rows.map(([label, value]) => (
        <div key={label} className="grid gap-1 px-4 py-3 text-[13px] sm:grid-cols-[200px_1fr]">
          <dt className="text-ink-3">{label}</dt>
          <dd className="min-w-0 text-ink">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

export default async function SettingsPage() {
  const [tNav, tHints, tEnt, tSettings, format, entitlements, access] = await Promise.all([
    getTranslations("nav"),
    getTranslations("pageHints"),
    getTranslations("settings.entitlements"),
    getTranslations("settings"),
    getFormatter(),
    fetchEntitlements(),
    fetchCoreAccess(),
  ]);
  const hasIdp = hasModule(entitlements, "idp");
  const hasFraud = hasModule(entitlements, "fraud");
  const coreEnabled = hasCore(entitlements);

  const moduleBadge = (enabled: boolean) => (
    <span className="inline-flex items-center gap-1.5 text-ink-2">
      <StatusGlyph status={enabled ? "passed" : "skipped"} className="size-3.5" />
      {enabled ? tEnt("enabled") : tEnt("notLicensed")}
    </span>
  );

  return (
    <Page description={tHints("settings")} title={tNav("settings")}>
      <div className="flex flex-col gap-8">
        <Section title={tEnt("title")} hint={tEnt("hint")}>
          <Rows
            rows={[
              [
                tEnt("license"),
                <span key="license" className="inline-flex items-center gap-1.5 text-ink-2">
                  <StatusGlyph status={licenseGlyph(entitlements.status)} className="size-3.5" />
                  {tEnt(`status.${entitlements.status}`)}
                </span>,
              ],
              [tEnt("idp"), moduleBadge(hasIdp)],
              [tEnt("fraud"), moduleBadge(hasFraud)],
              [tEnt("pipelines"), moduleBadge(coreEnabled)],
            ]}
          />
          {entitlements.warning ? (
            <output className="block rounded-lg border border-warn/40 bg-warn-wash px-3.5 py-2.5 text-[13px] text-ink">
              {entitlements.warning}
            </output>
          ) : null}
        </Section>

        {access.subject ? (
          <Section title={tSettings("access.title")} hint={tSettings("access.hint")}>
            <Rows
              rows={[
                [
                  tSettings("access.subject"),
                  <span key="subject" className="font-mono text-xs text-ink-2">
                    {access.subject}
                  </span>,
                ],
                [
                  tSettings("access.capabilities"),
                  access.permissions.length ? (
                    <span key="caps" className="flex flex-wrap gap-1.5">
                      {access.permissions.map((perm) => (
                        <span
                          key={perm}
                          className="inline-flex h-5 items-center rounded bg-selected px-2 font-mono text-2xs text-ink-2"
                        >
                          {perm}
                        </span>
                      ))}
                    </span>
                  ) : (
                    "—"
                  ),
                ],
              ]}
            />
          </Section>
        ) : null}

        {access.credits ? (
          <Section title={tSettings("credits.title")} hint={tSettings("credits.hint")}>
            <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-lg bg-line shadow-panel sm:grid-cols-4">
              {(
                [
                  [tSettings("credits.balance"), access.credits.balance],
                  [tSettings("credits.available"), access.credits.available],
                  [tSettings("credits.held"), access.credits.held],
                  [tSettings("credits.pagesCharged"), access.credits.pagesCharged],
                ] as const
              ).map(([label, value]) => (
                <div key={label} className="bg-panel px-4 py-3">
                  <dt className="text-xs text-ink-3">{label}</dt>
                  <dd className="mt-1 text-[22px] font-semibold tabular-nums text-ink">
                    {format.number(value)}
                  </dd>
                </div>
              ))}
            </dl>
          </Section>
        ) : null}
      </div>
    </Page>
  );
}
