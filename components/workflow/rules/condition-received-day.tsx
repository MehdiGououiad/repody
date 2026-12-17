"use client";

import { useTranslations } from "next-intl";
import { useState } from "react";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { today } from "@/lib/rules/conditions";
import type { DateUnit, Today } from "@/lib/types";

const UNITS = ["days", "months", "years"] as const;
const SIDES = ["on", "before", "after"] as const;
type Side = (typeof SIDES)[number];

function sideOf({ amount }: Today): Side {
  if (amount === 0) return "on";
  return amount < 0 ? "before" : "after";
}

/** The day the case is received, or so many days, months or years before or after it. */
export function ReceivedDay({
  value,
  onChange,
}: {
  value: Today;
  onChange: (value: Today) => void;
}) {
  const t = useTranslations("workflows.builder.rules.conditions");
  const side = sideOf(value);
  const sign = side === "before" ? -1 : 1;
  const [typed, setTyped] = useState(String(Math.abs(value.amount)));
  const count = (text: string) => {
    setTyped(text);
    const amount = Number.parseInt(text, 10);
    if (amount > 0) onChange(today(sign * amount, value.unit));
  };
  const setSide = (next: Side) => {
    if (next === "on") return onChange(today());
    const amount = Math.abs(value.amount) || 30;
    setTyped(String(amount));
    onChange(today(next === "before" ? -amount : amount, value.unit));
  };

  return (
    <>
      {side === "on" ? null : (
        <>
          <Input
            type="number"
            min={1}
            max={9999}
            step={1}
            value={typed}
            onChange={(event) => count(event.target.value)}
            onBlur={() => setTyped(String(Math.abs(value.amount)))}
            aria-label={t("dayCount")}
            className="w-20 text-xs tabular-nums"
          />
          <Select
            value={value.unit}
            onValueChange={(unit: string | null) =>
              unit !== null && onChange(today(value.amount, unit as DateUnit))
            }
          >
            <SelectTrigger className="w-24" aria-label={t("dayUnit")}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {UNITS.map((unit) => (
                <SelectItem key={unit} value={unit}>
                  {t(`units.${unit}`)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </>
      )}
      <Select
        value={side}
        onValueChange={(next: string | null) => next !== null && setSide(next as Side)}
      >
        <SelectTrigger className="w-auto min-w-48" aria-label={t("daySide")}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {SIDES.map((option) => (
            <SelectItem key={option} value={option}>
              {t(`received.${option}`)}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </>
  );
}
