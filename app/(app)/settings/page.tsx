import { headers } from "next/headers";
import { redirect } from "next/navigation";
import { getFormatter, getLocale, getTranslations } from "next-intl/server";
import { TeamSection } from "@/components/admin/team-section";
import { Page, Section } from "@/components/layout/page";
import { Button } from "@/components/ui/button";
import { StatusGlyph } from "@/components/ui/status-glyph";
import { fetchCoreActor, fetchCoreCredits } from "@/lib/api/core-server";
import { currentAccount, keycloakUrl, oidcEnabled } from "@/lib/auth/server";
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

function Rows({ rows }: { rows: ReadonlyArray<readonly [string, React.ReactNode]> }) {
  return (
    <dl className="divide-y divide-line rounded-lg shadow-panel">
      {rows.map(([label, value]) => (
        <div key={label} className="grid gap-1 px-4 py-3 text-[13px] sm:grid-cols-[200px_1fr]">
          <dt className="text-ink-3">{label}</dt>
          <dd className="min-w-0 wrap-anywhere text-ink">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** Keycloak asks for the new password, then comes back here. */
async function changePassword() {
  "use server";
  const params = { kc_action: "UPDATE_PASSWORD", ui_locales: await getLocale() };
  redirect(await keycloakUrl("/settings", params, await headers()));
}

export default async function SettingsPage() {
  const [tNav, tHints, tEnt, tSettings, format, entitlements, account, credits, actor] =
    await Promise.all([
      getTranslations("nav"),
      getTranslations("pageHints"),
      getTranslations("settings.entitlements"),
      getTranslations("settings"),
      getFormatter(),
      fetchEntitlements(),
      headers().then(currentAccount),
      fetchCoreCredits(),
      fetchCoreActor(),
    ]);
  const hasIdp = hasModule(entitlements, "idp");
  const hasFraud = hasModule(entitlements, "fraud");
  const coreEnabled = hasCore(entitlements);
  const name = account?.name?.trim();
  const email = account?.email?.trim();
  const profileRows = (
    [
      [tSettings("account.name"), name === email ? null : name],
      [tSettings("account.email"), email],
    ] as const
  ).filter(([, value]) => value);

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

        {profileRows.length ? (
          <Section
            title={tSettings("account.title")}
            actions={
              oidcEnabled ? (
                <form action={changePassword}>
                  <Button type="submit" size="sm">
                    {tSettings("account.changePassword")}
                  </Button>
                </form>
              ) : null
            }
          >
            <Rows rows={profileRows} />
          </Section>
        ) : null}

        {actor?.account_id && actor.permissions.includes("team:manage") ? (
          <TeamSection account={actor.account_id} title={tSettings("team")} />
        ) : null}

        {credits ? (
          <Section title={tSettings("credits.title")} hint={tSettings("credits.hint")}>
            <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-lg bg-line shadow-panel sm:grid-cols-4">
              {(
                [
                  [tSettings("credits.balance"), credits.balance],
                  [tSettings("credits.available"), credits.available],
                  [tSettings("credits.held"), credits.held],
                  [tSettings("credits.pagesCharged"), credits.pagesCharged],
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
