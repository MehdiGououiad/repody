import { getTranslations } from "next-intl/server";
import { AdminArea } from "@/components/admin/admin-area";
import { Page } from "@/components/layout/page";
import { requireCoreAdmin } from "@/lib/api/core-server";

export async function generateMetadata() {
  return { title: (await getTranslations("admin"))("title") };
}

export default async function AdminPage() {
  await requireCoreAdmin();
  const [t, tHints] = await Promise.all([getTranslations("admin"), getTranslations("pageHints")]);
  return (
    <Page title={t("title")} description={tHints("admin")}>
      <AdminArea />
    </Page>
  );
}
