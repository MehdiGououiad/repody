"use client";

import { useQuery } from "@tanstack/react-query";
import { getListPeopleQueryOptions } from "@/lib/api/generated/core/platform/platform";

/** The name behind an id Core recorded, or the start of the id of someone who never signed in. */
export function Person({ id }: Readonly<{ id: string }>) {
  const { data } = useQuery({ ...getListPeopleQueryOptions(), staleTime: 60_000, retry: false });
  const name = data?.find((person) => person.id === id)?.name;
  return <span title={id}>{name ?? (id.length > 12 ? `${id.slice(0, 8)}…` : id)}</span>;
}
