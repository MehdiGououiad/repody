"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useShortcut } from "@ui-sdk/react/shortcuts";
import { toast } from "@ui-sdk/react/toast";
import { Check, Link2, Plus } from "lucide-react";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { useState } from "react";
import { Crumb, Page } from "@/components/layout/page";
import { Button } from "@/components/ui/button";
import { Kbd } from "@/components/ui/kbd";
import { ResizableGroup, ResizableHandle, ResizablePanel } from "@/components/ui/resizable";
import { StatusGlyph } from "@/components/ui/status-glyph";
import { Tooltip } from "@/components/ui/tooltip";
import { getListFraudAnalysesQueryKey } from "@/lib/api/generated/core/fraud/fraud";
import { useCan } from "@/components/auth/access-context";
import { useCopyToClipboard } from "@/lib/hooks/use-copy-to-clipboard";
import { useMediaQuery } from "@/lib/hooks/use-media-query";
import { cn } from "@/lib/utils";
import { FindingsPanel } from "./findings-panel";
import { ForensicViewer } from "./forensic-viewer";
import { formatSourceLabel, severityBadgeClass, severityToGlyph, shortAnalysisId } from "./helpers";
import { NewScanDrawer } from "./new-scan-drawer";
import type { FraudAnalysis, FraudFinding } from "./types";

export function FraudWorkbench({ analysis }: { analysis: FraudAnalysis }) {
  const t = useTranslations("fraud");
  const router = useRouter();
  const queryClient = useQueryClient();
  const wide = useMediaQuery("(min-width: 1024px)");
  const { copied, copy } = useCopyToClipboard();
  const findings = analysis.findings ?? [];
  const generatedArtifacts = analysis.generated_artifacts ?? [];
  const [drawerOpen, setDrawerOpen] = useState(false);
  const canCreate = useCan("case:write");
  const [selectedFinding, setSelectedFinding] = useState<FraudFinding | null>(findings[0] ?? null);

  useShortcut("escape", () => router.push("/fraud"), { description: t("title") });
  useShortcut("c", () => setDrawerOpen(true), {
    description: t("newScan"),
    when: () => canCreate,
  });

  const displayTitle = formatSourceLabel(analysis.source_filenames, shortAnalysisId(analysis.id));

  async function handleCopyPermalink() {
    const url = `${window.location.origin}/fraud/${encodeURIComponent(analysis.id)}`;
    const ok = await copy(url);
    if (ok) {
      toast.success(t("permalinkCopied"));
    } else {
      toast.error(t("copyFailed"));
    }
  }

  return (
    <Page
      trail={<Crumb href="/fraud">{t("title")}</Crumb>}
      title={<span className="truncate">{displayTitle}</span>}
      description={
        <span className="inline-flex items-center gap-2 font-mono text-xs text-ink-3">
          <span>{analysis.id}</span>
          <span>·</span>
          <span>{t("findingsCount", { count: findings.length })}</span>
        </span>
      }
      status={
        <span
          className={cn(
            "hidden items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium sm:inline-flex",
            severityBadgeClass(analysis.severity),
          )}
        >
          <StatusGlyph status={severityToGlyph(analysis.severity)} />
          {t(`severity.${analysis.severity}`)}
          <span className="font-mono tabular-nums">{analysis.risk_score}</span>
        </span>
      }
      actions={
        <div className="flex items-center gap-1.5">
          <Tooltip label={t("copyPermalink")}>
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              aria-label={t("copyPermalink")}
              onClick={() => void handleCopyPermalink()}
            >
              {copied ? <Check className="text-pass" aria-hidden /> : <Link2 aria-hidden />}
            </Button>
          </Tooltip>
          {canCreate ? (
            <Button type="button" variant="primary" size="sm" onClick={() => setDrawerOpen(true)}>
              <Plus aria-hidden />
              <span className="max-sm:sr-only">{t("newScan")}</span>
              <Kbd className="max-sm:hidden">C</Kbd>
            </Button>
          ) : null}
        </div>
      }
      bleed
    >
      {wide ? (
        <ResizableGroup className="h-[calc(100dvh-3.5rem)]" autoSaveId="fraud-workbench-split">
          <ResizablePanel defaultSize={58} minSize={35} className="min-w-0">
            <ForensicViewer
              analysisId={analysis.id}
              artifacts={generatedArtifacts}
              findings={findings}
              selectedFinding={selectedFinding}
              onSelectFinding={setSelectedFinding}
            />
          </ResizablePanel>
          <ResizableHandle withHandle aria-label={t("resizePanels")} />
          <ResizablePanel
            defaultSize={42}
            minSize={30}
            className="min-w-0 overflow-y-auto overscroll-contain bg-panel"
          >
            <FindingsPanel
              analysis={analysis}
              selectedFinding={selectedFinding}
              onSelectFinding={setSelectedFinding}
            />
          </ResizablePanel>
        </ResizableGroup>
      ) : (
        <div className="flex flex-col">
          <div className="min-h-[420px] border-b border-line">
            <ForensicViewer
              analysisId={analysis.id}
              artifacts={generatedArtifacts}
              findings={findings}
              selectedFinding={selectedFinding}
              onSelectFinding={setSelectedFinding}
            />
          </div>
          <FindingsPanel
            analysis={analysis}
            selectedFinding={selectedFinding}
            onSelectFinding={setSelectedFinding}
          />
        </div>
      )}

      <NewScanDrawer
        open={drawerOpen}
        onOpenChange={setDrawerOpen}
        onSuccess={(analysisId) => {
          setDrawerOpen(false);
          void queryClient.invalidateQueries({ queryKey: getListFraudAnalysesQueryKey() });
          router.push(`/fraud/${encodeURIComponent(analysisId)}`);
        }}
      />
    </Page>
  );
}
