import { getTranslations } from "next-intl/server";
import { Page, Section } from "@/components/layout/page";
import { AccessOverview } from "@/components/settings/access-overview";
import { PlatformOverview, Rows } from "@/components/settings/platform-overview";
import { StatusGlyph } from "@/components/ui/status-glyph";
import { fetchAccess, fetchPlatformConfig } from "@/lib/api/server";
import { hasCore, hasLegacyIdp, hasModule, type LicenseStatus } from "@/modules/core/entitlements";
import { fetchEntitlements } from "@/modules/core/server-entitlements";

export async function generateMetadata() {
  return { title: (await getTranslations("nav"))("settings") };
}

function licenseGlyph(status: LicenseStatus) {
  if (status === "active") return "passed" as const;
  if (status === "grace") return "warning" as const;
  return "failed" as const;
}

export default async function SettingsPage() {
  const [tNav, tHints, tEnt, entitlements] = await Promise.all([
    getTranslations("nav"),
    getTranslations("pageHints"),
    getTranslations("settings.entitlements"),
    fetchEntitlements(),
  ]);
  const hasIdp = hasModule(entitlements, "idp");
  const hasFraud = hasModule(entitlements, "fraud");
  const coreEnabled = hasCore(entitlements);
  const access = hasLegacyIdp(entitlements) ? await fetchAccess() : null;
  const platform = access?.permissions.includes("metrics:read")
    ? await fetchPlatformConfig()
    : null;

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
        {access ? <AccessOverview access={access} /> : null}
        {platform ? <PlatformOverview platform={platform} /> : null}
      </div>
    </Page>
  );
}
