"use client";

import { ToolbarButton } from "@ui-sdk/react/toolbar";
import { ChevronLeft, ChevronRight, RotateCcw, Scan, ZoomIn, ZoomOut } from "lucide-react";
import { useTranslations } from "next-intl";
import { useMemo, useState } from "react";
import { TransformComponent, TransformWrapper } from "react-zoom-pan-pinch";
import { Button, buttonVariants } from "@/components/ui/button";
import { ToggleButton, Toolbar, ToolbarSeparator } from "@/components/ui/toolbar";
import { Tooltip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { findingText } from "./finding-text";
import {
  artifactImageUrl,
  findingMatchesPage,
  matchEvidencePage,
  normalizeBboxToPercent,
  previewPages,
} from "./helpers";
import type { ArtifactRef, FraudFinding } from "./types";

type ViewerProps = {
  analysisId: string;
  artifacts: readonly ArtifactRef[];
  findings: readonly FraudFinding[];
  selectedFinding: FraudFinding | null;
  onSelectFinding: (finding: FraudFinding) => void;
};

function ForensicImageCanvas({
  canvasKey,
  baseImage,
  bboxFindings,
  showBoxes,
  onToggleBoxes,
  selectedFinding,
  onSelectFinding,
}: {
  canvasKey: string;
  baseImage: string;
  bboxFindings: readonly FraudFinding[];
  showBoxes: boolean;
  onToggleBoxes: (next: boolean) => void;
  selectedFinding: FraudFinding | null;
  onSelectFinding: (finding: FraudFinding) => void;
}) {
  const t = useTranslations("fraud");

  return (
    <TransformWrapper key={canvasKey} initialScale={1} minScale={0.5} maxScale={6} centerOnInit>
      {({ zoomIn, zoomOut, resetTransform }) => (
        <div className="flex min-h-0 flex-1 flex-col">
          <div className="flex items-center justify-end border-b border-line bg-raised px-3 py-1.5">
            <Toolbar aria-label={t("viewerToolbarLabel")}>
              <Tooltip label={t("zoomIn")}>
                <ToolbarButton
                  onClick={() => zoomIn()}
                  aria-label={t("zoomIn")}
                  className={buttonVariants({ variant: "ghost", size: "icon-xs" })}
                >
                  <ZoomIn aria-hidden />
                </ToolbarButton>
              </Tooltip>
              <Tooltip label={t("zoomOut")}>
                <ToolbarButton
                  onClick={() => zoomOut()}
                  aria-label={t("zoomOut")}
                  className={buttonVariants({ variant: "ghost", size: "icon-xs" })}
                >
                  <ZoomOut aria-hidden />
                </ToolbarButton>
              </Tooltip>
              <Tooltip label={t("resetZoom")}>
                <ToolbarButton
                  onClick={() => resetTransform()}
                  aria-label={t("resetZoom")}
                  className={buttonVariants({ variant: "ghost", size: "icon-xs" })}
                >
                  <RotateCcw aria-hidden />
                </ToolbarButton>
              </Tooltip>
              {bboxFindings.length > 0 ? (
                <>
                  <ToolbarSeparator />
                  <Tooltip label={showBoxes ? t("hideBoxes") : t("showBoxes")}>
                    <ToggleButton
                      size="xs"
                      pressed={showBoxes}
                      onPressedChange={onToggleBoxes}
                      aria-label={t("toggleBoxes")}
                    >
                      <Scan aria-hidden />
                      <span>{showBoxes ? t("hideBoxes") : t("showBoxes")}</span>
                    </ToggleButton>
                  </Tooltip>
                </>
              ) : null}
            </Toolbar>
          </div>

          <div className="relative flex min-h-[360px] flex-1 items-center justify-center overflow-hidden bg-canvas p-4">
            <TransformComponent
              wrapperStyle={{
                width: "100%",
                height: "100%",
                maxHeight: "calc(100dvh - 13rem)",
              }}
            >
              <div className="relative inline-block">
                {/* oxlint-disable-next-line nextjs/no-img-element -- page preview streamed by the API */}
                <img
                  src={baseImage}
                  alt={t("documentAlt")}
                  className="block max-h-[68dvh] w-auto select-none object-contain"
                />
                {showBoxes
                  ? bboxFindings.map((item) => {
                      if (!item.bbox) return null;
                      const boxStyle = normalizeBboxToPercent(item.bbox);
                      const isSelected = selectedFinding === item;
                      const { title } = findingText(t, item);
                      return (
                        <button
                          key={`${item.source_artifact_id ?? "doc"}-${item.code}-${item.page ?? 0}-${boxStyle.left}-${boxStyle.top}`}
                          type="button"
                          aria-pressed={isSelected}
                          onClick={() => onSelectFinding(item)}
                          aria-label={title}
                          style={boxStyle}
                          className={cn(
                            "group/bbox absolute cursor-pointer rounded-sm border-2 outline-none transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-focus",
                            isSelected
                              ? "border-accent bg-accent/15 shadow-[0_0_0_2px_var(--focus)]"
                              : "border-fail bg-fail/10 hover:bg-fail/20",
                          )}
                        >
                          <span
                            className={cn(
                              "pointer-events-none absolute -top-5 start-0 whitespace-nowrap rounded px-1 py-0.5 text-2xs font-medium shadow-panel transition-opacity",
                              isSelected
                                ? "bg-accent text-on-accent opacity-100"
                                : "bg-overlay text-ink opacity-0 group-hover/bbox:opacity-100 group-focus-visible/bbox:opacity-100",
                            )}
                          >
                            {title}
                          </span>
                        </button>
                      );
                    })
                  : null}
              </div>
            </TransformComponent>
          </div>
        </div>
      )}
    </TransformWrapper>
  );
}

/** The document's page previews, with a box over each finding that points to a place on the page. */
export function ForensicViewer({
  analysisId,
  artifacts,
  findings,
  selectedFinding,
  onSelectFinding,
}: ViewerProps) {
  const t = useTranslations("fraud");
  const pages = useMemo(() => previewPages(artifacts), [artifacts]);
  const singleSource = useMemo(
    () => new Set(artifacts.map((art) => art.source_artifact_id).filter(Boolean)).size <= 1,
    [artifacts],
  );
  const [showBoxes, setShowBoxes] = useState(true);
  // The page the reviewer picked, until they select another finding.
  const [picked, setPicked] = useState<{ finding: FraudFinding | null; index: number } | null>(
    null,
  );

  const findingIndex = selectedFinding
    ? matchEvidencePage(
        pages,
        selectedFinding.page,
        selectedFinding.source_artifact_id,
        singleSource,
      )
    : -1;
  const index = Math.min(
    picked?.finding === selectedFinding ? picked.index : Math.max(0, findingIndex),
    Math.max(0, pages.length - 1),
  );
  const active = pages[index] ?? null;

  const bboxFindings = useMemo(
    () => findings.filter((item) => findingMatchesPage(item, active, singleSource)),
    [findings, active, singleSource],
  );

  if (!active) {
    return (
      <div className="bg-ruled flex h-full min-h-[380px] flex-col items-center justify-center p-8 text-center">
        <p className="max-w-sm text-[13px] text-ink-3">{t("viewerEmpty")}</p>
      </div>
    );
  }

  const showPage = (next: number) => setPicked({ finding: selectedFinding, index: next });

  return (
    <div className="flex h-full min-h-0 flex-col bg-canvas">
      <ForensicImageCanvas
        canvasKey={active.artifact.artifact_id}
        baseImage={artifactImageUrl(analysisId, active.artifact.artifact_id)}
        bboxFindings={bboxFindings}
        showBoxes={showBoxes}
        onToggleBoxes={setShowBoxes}
        selectedFinding={selectedFinding}
        onSelectFinding={onSelectFinding}
      />

      {pages.length > 1 ? (
        <div className="flex items-center justify-between gap-2 border-t border-line bg-panel px-3 py-1.5">
          <div className="flex items-center gap-1 overflow-x-auto">
            {pages.map((entry, idx) => {
              const isActive = idx === index;
              return (
                <Button
                  key={entry.artifact.artifact_id}
                  type="button"
                  variant={isActive ? "secondary" : "ghost"}
                  size="xs"
                  aria-pressed={isActive}
                  onClick={() => showPage(idx)}
                >
                  {t("artifactPage", { page: entry.page })}
                </Button>
              );
            })}
          </div>
          <div className="flex shrink-0 items-center gap-1 text-xs tabular-nums text-ink-3">
            <span>{t("artifactPosition", { current: index + 1, total: pages.length })}</span>
            <Button
              type="button"
              variant="ghost"
              size="icon-xs"
              disabled={index <= 0}
              onClick={() => showPage(index - 1)}
              aria-label={t("prevArtifact")}
            >
              <ChevronLeft aria-hidden />
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="icon-xs"
              disabled={index >= pages.length - 1}
              onClick={() => showPage(index + 1)}
              aria-label={t("nextArtifact")}
            >
              <ChevronRight aria-hidden />
            </Button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
