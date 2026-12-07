"use client";

import { ToolbarButton } from "@ui-sdk/react/toolbar";
import { ChevronLeft, ChevronRight, RotateCcw, Scan, ZoomIn, ZoomOut } from "lucide-react";
import { useTranslations } from "next-intl";
import { useMemo, useState } from "react";
import { ReactCompareSlider, ReactCompareSliderImage } from "react-compare-slider";
import { TransformComponent, TransformWrapper } from "react-zoom-pan-pinch";
import { Button, buttonVariants } from "@/components/ui/button";
import {
  Slider,
  SliderControl,
  SliderRange,
  SliderThumb,
  SliderTrack,
} from "@/components/ui/slider";
import { Tabs, TabsList, TabsPanel, TabsTab } from "@/components/ui/tabs";
import { ToggleButton, Toolbar, ToolbarSeparator } from "@/components/ui/toolbar";
import { Tooltip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import {
  artifactImageUrl,
  findingMatchesPage,
  groupArtifactsByKind,
  locateFindingEvidence,
  matchEvidencePage,
  normalizeBboxToPercent,
} from "./helpers";
import type { ArtifactRef, FraudFinding } from "./types";

type ViewerTab = "heatmap" | "diff" | "original";

type ViewerProps = {
  analysisId: string;
  previewUrl?: string | null;
  artifacts: readonly ArtifactRef[];
  findings: readonly FraudFinding[];
  selectedFinding: FraudFinding | null;
  onSelectFinding: (finding: FraudFinding) => void;
};

function ForensicImageCanvas({
  canvasKey,
  baseImage,
  overlayUrl,
  opacity,
  bboxFindings,
  showBoxes,
  onToggleBoxes,
  selectedFinding,
  onSelectFinding,
}: {
  canvasKey: string;
  baseImage: string | null;
  overlayUrl?: string | null;
  opacity: number;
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
                {baseImage ? (
                  // oxlint-disable-next-line nextjs/no-img-element -- dynamic forensic evidence stream
                  <img
                    src={baseImage}
                    alt={t("documentAlt")}
                    className="block max-h-[68dvh] w-auto select-none object-contain"
                  />
                ) : null}
                {overlayUrl && baseImage !== overlayUrl ? (
                  // oxlint-disable-next-line nextjs/no-img-element -- dynamic API heatmap stream
                  <img
                    src={overlayUrl}
                    alt={t("heatmapAlt")}
                    style={{ opacity: opacity / 100 }}
                    className="pointer-events-none absolute inset-0 size-full object-contain"
                  />
                ) : null}
                {showBoxes
                  ? bboxFindings.map((item) => {
                      if (!item.bbox) return null;
                      const boxStyle = normalizeBboxToPercent(item.bbox);
                      const isSelected = selectedFinding === item;
                      return (
                        <button
                          key={`${item.source_artifact_id ?? "doc"}-${item.code}-${item.page ?? 0}-${boxStyle.left}-${boxStyle.top}`}
                          type="button"
                          aria-pressed={isSelected}
                          onClick={() => onSelectFinding(item)}
                          aria-label={`${item.code}: ${item.title}`}
                          title={`${item.code}: ${item.title}`}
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
                              "pointer-events-none absolute -top-5 start-0 whitespace-nowrap rounded px-1 py-0.5 font-mono text-2xs font-medium shadow-panel transition-opacity",
                              isSelected
                                ? "bg-accent text-on-accent opacity-100"
                                : "bg-overlay text-ink opacity-0 group-hover/bbox:opacity-100 group-focus-visible/bbox:opacity-100",
                            )}
                          >
                            {item.code}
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

export function ForensicViewer({
  analysisId,
  previewUrl = null,
  artifacts,
  findings,
  selectedFinding,
  onSelectFinding,
}: ViewerProps) {
  const t = useTranslations("fraud");
  const { sources, heatmaps, diffs } = useMemo(() => groupArtifactsByKind(artifacts), [artifacts]);
  const legacySingleSource = useMemo(() => {
    const ids = new Set(
      artifacts.map((art) => art.source_artifact_id).filter((id): id is string => Boolean(id)),
    );
    return ids.size <= 1;
  }, [artifacts]);

  const initialTab: ViewerTab =
    diffs.length > 0 && selectedFinding?.code === "PDF_REVISION_VISUAL_CHANGE"
      ? "diff"
      : heatmaps.length > 0 || previewUrl || sources.length > 0
        ? "heatmap"
        : diffs.length > 0
          ? "diff"
          : "original";

  const locatedForSelected = useMemo(
    () =>
      selectedFinding
        ? locateFindingEvidence(
            selectedFinding,
            { heatmap: heatmaps, diff: diffs, original: sources },
            legacySingleSource,
          )
        : null,
    [selectedFinding, heatmaps, diffs, sources, legacySingleSource],
  );

  const [tabOverride, setTabOverride] = useState<{
    finding: FraudFinding | null;
    tab: ViewerTab;
  } | null>(null);
  const [opacity, setOpacity] = useState(75);
  const [showBoxes, setShowBoxes] = useState(true);
  const [heatmapOverride, setHeatmapOverride] = useState<{
    finding: FraudFinding | null;
    index: number;
  } | null>(null);
  const [diffOverride, setDiffOverride] = useState<{
    finding: FraudFinding | null;
    index: number;
  } | null>(null);
  const [sourceOverride, setSourceOverride] = useState<{
    finding: FraudFinding | null;
    index: number;
  } | null>(null);

  const activeTab: ViewerTab =
    tabOverride?.finding === selectedFinding
      ? tabOverride.tab
      : (locatedForSelected?.tab ?? initialTab);
  const heatmapIndex =
    heatmapOverride?.finding === selectedFinding
      ? heatmapOverride.index
      : locatedForSelected?.tab === "heatmap"
        ? locatedForSelected.index
        : 0;
  const diffIndex =
    diffOverride?.finding === selectedFinding
      ? diffOverride.index
      : locatedForSelected?.tab === "diff"
        ? locatedForSelected.index
        : 0;
  const sourceIndex =
    sourceOverride?.finding === selectedFinding
      ? sourceOverride.index
      : locatedForSelected?.tab === "original"
        ? locatedForSelected.index
        : 0;

  const setActiveTab = (tab: ViewerTab) => setTabOverride({ finding: selectedFinding, tab });
  const setHeatmapIndex = (next: number | ((prev: number) => number)) =>
    setHeatmapOverride({
      finding: selectedFinding,
      index: typeof next === "function" ? next(heatmapIndex) : next,
    });
  const setDiffIndex = (next: number | ((prev: number) => number)) =>
    setDiffOverride({
      finding: selectedFinding,
      index: typeof next === "function" ? next(diffIndex) : next,
    });
  const setSourceIndex = (next: number | ((prev: number) => number)) =>
    setSourceOverride({
      finding: selectedFinding,
      index: typeof next === "function" ? next(sourceIndex) : next,
    });

  const activeHeatmap = heatmaps[Math.min(heatmapIndex, Math.max(0, heatmaps.length - 1))] ?? null;
  const activeDiff = diffs[Math.min(diffIndex, Math.max(0, diffs.length - 1))] ?? null;
  const activeSource = useMemo(() => {
    if (activeTab === "heatmap" && activeHeatmap) {
      const matchedIdx = matchEvidencePage(
        sources,
        activeHeatmap.page,
        activeHeatmap.artifact.source_artifact_id,
        legacySingleSource,
      );
      if (matchedIdx >= 0) return sources[matchedIdx] ?? null;
    }
    return sources[Math.min(sourceIndex, Math.max(0, sources.length - 1))] ?? null;
  }, [activeTab, activeHeatmap, sources, sourceIndex, legacySingleSource]);

  const sourceUrl =
    previewUrl ??
    (activeSource ? artifactImageUrl(analysisId, activeSource.artifact.artifact_id) : null);
  const heatmapUrl = activeHeatmap
    ? artifactImageUrl(analysisId, activeHeatmap.artifact.artifact_id)
    : null;
  const diffUrl = activeDiff ? artifactImageUrl(analysisId, activeDiff.artifact.artifact_id) : null;
  const baseImage = sourceUrl ?? heatmapUrl;

  const activeEvidence =
    activeTab === "diff"
      ? activeDiff
      : activeTab === "original"
        ? activeSource
        : (activeHeatmap ?? activeSource);

  const bboxFindings = useMemo(
    () => findings.filter((item) => findingMatchesPage(item, activeEvidence, legacySingleSource)),
    [findings, activeEvidence, legacySingleSource],
  );

  if (!baseImage && !diffUrl) {
    return (
      <div className="bg-ruled flex h-full min-h-[380px] flex-col items-center justify-center p-8 text-center">
        <p className="max-w-sm text-[13px] text-ink-3">{t("viewerEmpty")}</p>
      </div>
    );
  }

  const activeList = activeTab === "diff" ? diffs : activeTab === "original" ? sources : heatmaps;
  const activeListIndex =
    activeTab === "diff"
      ? Math.min(diffIndex, Math.max(0, diffs.length - 1))
      : activeTab === "original"
        ? Math.min(sourceIndex, Math.max(0, sources.length - 1))
        : Math.min(heatmapIndex, Math.max(0, heatmaps.length - 1));

  function setListIndex(next: number) {
    if (activeTab === "diff") {
      setDiffIndex(next);
    } else if (activeTab === "original") {
      setSourceIndex(next);
    } else {
      setHeatmapIndex(next);
    }
  }

  return (
    <div className="flex h-full min-h-0 flex-col bg-canvas">
      <Tabs
        value={activeTab}
        onValueChange={(value) => {
          if (value === "heatmap" || value === "diff" || value === "original") {
            setActiveTab(value);
          }
        }}
        className="flex min-h-0 flex-1 flex-col"
      >
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line bg-panel px-3 py-2">
          <TabsList variant="segmented">
            <TabsTab value="heatmap" disabled={!baseImage}>
              {t("tabHeatmap")}
            </TabsTab>
            <TabsTab value="diff" disabled={!diffUrl}>
              {t("tabRevisionDiff")}
            </TabsTab>
            {sourceUrl ? <TabsTab value="original">{t("tabOriginal")}</TabsTab> : null}
          </TabsList>

          {activeTab === "heatmap" && heatmapUrl && baseImage !== heatmapUrl ? (
            <div className="flex items-center gap-2.5 text-xs text-ink-2">
              <span className="shrink-0 text-ink-3">{t("overlayOpacity")}</span>
              <Slider
                min={0}
                max={100}
                step={5}
                value={opacity}
                onValueChange={(next) =>
                  setOpacity(typeof next === "number" ? next : (next[0] ?? 75))
                }
                className="w-24"
              >
                <SliderControl>
                  <SliderTrack>
                    <SliderRange />
                    <SliderThumb aria-label={t("overlayOpacity")} />
                  </SliderTrack>
                </SliderControl>
              </Slider>
              <span className="w-9 text-end font-mono text-xs tabular-nums text-ink-3">
                {opacity}%
              </span>
            </div>
          ) : null}
        </div>

        <TabsPanel value="heatmap" className="flex min-h-0 flex-1 flex-col">
          <ForensicImageCanvas
            canvasKey={`heatmap-${activeHeatmap?.artifact.artifact_id ?? activeSource?.artifact.artifact_id ?? "none"}`}
            baseImage={baseImage}
            overlayUrl={heatmapUrl}
            opacity={opacity}
            bboxFindings={bboxFindings}
            showBoxes={showBoxes}
            onToggleBoxes={setShowBoxes}
            selectedFinding={selectedFinding}
            onSelectFinding={onSelectFinding}
          />
        </TabsPanel>

        <TabsPanel value="diff" className="flex min-h-0 flex-1 items-center justify-center p-4">
          {diffUrl ? (
            <div className="max-h-[72dvh] w-full overflow-hidden rounded-lg border border-line bg-panel shadow-panel">
              {sourceUrl && sourceUrl !== diffUrl ? (
                <ReactCompareSlider
                  itemOne={<ReactCompareSliderImage src={sourceUrl} alt={t("documentAlt")} />}
                  itemTwo={<ReactCompareSliderImage src={diffUrl} alt={t("diffAlt")} />}
                  className="max-h-[70dvh]"
                />
              ) : (
                // oxlint-disable-next-line nextjs/no-img-element -- composite side-by-side PDF revision PNG emitted by repody-fraud
                <img
                  src={diffUrl}
                  alt={t("diffAlt")}
                  className="mx-auto block max-h-[70dvh] w-auto object-contain"
                />
              )}
            </div>
          ) : null}
        </TabsPanel>

        {sourceUrl ? (
          <TabsPanel value="original" className="flex min-h-0 flex-1 flex-col">
            <ForensicImageCanvas
              canvasKey={`original-${activeSource?.artifact.artifact_id ?? "preview"}`}
              baseImage={sourceUrl}
              opacity={0}
              bboxFindings={bboxFindings}
              showBoxes={showBoxes}
              onToggleBoxes={setShowBoxes}
              selectedFinding={selectedFinding}
              onSelectFinding={onSelectFinding}
            />
          </TabsPanel>
        ) : null}
      </Tabs>

      {activeList.length > 1 ? (
        <div className="flex items-center justify-between gap-2 border-t border-line bg-panel px-3 py-1.5">
          <div className="flex items-center gap-1 overflow-x-auto">
            {activeList.map((entry, idx) => {
              const isActive = idx === activeListIndex;
              return (
                <Button
                  key={entry.artifact.artifact_id}
                  type="button"
                  variant={isActive ? "secondary" : "ghost"}
                  size="xs"
                  aria-pressed={isActive}
                  onClick={() => setListIndex(idx)}
                >
                  {t("artifactPage", { page: entry.page })}
                </Button>
              );
            })}
          </div>
          <div className="flex shrink-0 items-center gap-1 text-xs tabular-nums text-ink-3">
            <span>
              {t("artifactPosition", { current: activeListIndex + 1, total: activeList.length })}
            </span>
            <Button
              type="button"
              variant="ghost"
              size="icon-xs"
              disabled={activeListIndex <= 0}
              onClick={() => setListIndex(Math.max(0, activeListIndex - 1))}
              aria-label={t("prevArtifact")}
            >
              <ChevronLeft aria-hidden />
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="icon-xs"
              disabled={activeListIndex >= activeList.length - 1}
              onClick={() => setListIndex(Math.min(activeList.length - 1, activeListIndex + 1))}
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
