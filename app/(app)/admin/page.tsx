import { getTranslations } from "next-intl/server";
import { AdminArea } from "@/components/admin/admin-area";
import { Page } from "@/components/layout/page";
import { requireAdmin } from "@/lib/api/admin-server";

export async function generateMetadata() {
  return { title: (await getTranslations("admin"))("title") };
}

export default async function AdminPage() {
  await requireAdmin();
  const t = await getTranslations("admin");
  return (
    <Page description={(await getTranslations("pageHints"))("admin")} title={t("title")}>
      <AdminArea />
    </Page>
  );
}
