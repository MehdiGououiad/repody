"use client";

import { useQuery } from "@tanstack/react-query";
import { useTranslations } from "next-intl";
import { getListPeopleQueryOptions } from "@/lib/api/generated/core/platform/platform";

/**
 * The name behind an id Core recorded. What the pipeline did itself (`system:…`) is Repody's, and
 * someone who never signed in is shown by the start of their id.
 */
export function Person({ id }: Readonly<{ id: string }>) {
  const t = useTranslations("common");
  const { data } = useQuery({ ...getListPeopleQueryOptions(), staleTime: 60_000, retry: false });
  const name = id.startsWith("system:")
    ? t("doneBySystem")
    : data?.find((person) => person.id === id)?.name;
  return <span title={id}>{name ?? (id.length > 12 ? `${id.slice(0, 8)}…` : id)}</span>;
}
