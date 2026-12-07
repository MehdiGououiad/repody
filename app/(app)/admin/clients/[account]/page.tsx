import { notFound } from "next/navigation";
import { getTranslations } from "next-intl/server";
import { ClientPage } from "@/components/admin/client-page";
import { requireCoreAdmin } from "@/lib/api/core-server";

function decodeAccount(raw: string): string | null {
  try {
    return decodeURIComponent(raw);
  } catch {
    return null;
  }
}

export async function generateMetadata({ params }: { params: Promise<{ account: string }> }) {
  const [{ account }, t] = await Promise.all([params, getTranslations("admin")]);
  return { title: `${decodeAccount(account) ?? account} · ${t("title")}` };
}

export default async function AdminClientPage({
  params,
}: {
  params: Promise<{ account: string }>;
}) {
  await requireCoreAdmin();
  const { account } = await params;
  const decoded = decodeAccount(account);
  if (!decoded) notFound();
  return <ClientPage account={decoded} />;
}
