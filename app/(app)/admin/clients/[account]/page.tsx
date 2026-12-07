import { getTranslations } from "next-intl/server";
import { ClientPage } from "@/components/admin/client-page";
import { requireCoreAdmin } from "@/lib/api/core-server";

export async function generateMetadata({ params }: { params: Promise<{ account: string }> }) {
  const [{ account }, t] = await Promise.all([params, getTranslations("admin")]);
  return { title: `${decodeURIComponent(account)} · ${t("title")}` };
}

export default async function AdminClientPage({
  params,
}: {
  params: Promise<{ account: string }>;
}) {
  await requireCoreAdmin();
  const { account } = await params;
  return <ClientPage account={decodeURIComponent(account)} />;
}
