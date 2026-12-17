"use client";

import { useQuery } from "@tanstack/react-query";
import { ChevronLeft, ChevronRight, Download, ZoomIn, ZoomOut } from "lucide-react";
import dynamic from "next/dynamic";
import { useTranslations } from "next-intl";
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { StatusGlyph } from "@/components/ui/status-glyph";
import { Tooltip } from "@/components/ui/tooltip";
import { isTransientApiError } from "@/lib/api/api-error";
import {
  downloadCaseArtifact,
  getDownloadCaseArtifactUrl,
} from "@/lib/api/generated/core/cases/cases";
import { cn } from "@/lib/utils";
import {
  documentLabel,
  isUnconfirmed,
  unconfirmedMessage,
  type ValueBox,
  type ValueLocation,
} from "./helpers";
import type { CaseRecord } from "./types";

const PdfPage = dynamic(() => import("./pdf-page"), { ssr: false });

const ZOOMS = [1, 1.5, 2, 3] as const;
// A page is drawn again only when it needs this many more pixels, not at each step of a resize.
const PIXEL_STEP = 256;

type SourceDocument = CaseRecord["artifacts"][number];

/** A value the reviewer picked, and where its document prints it. */
export type ViewerTarget = ValueLocation & {
  /** Changes at each pick, so picking a value again comes back to it. */
  pick: string;
  name: string;
  value: string;
  /** A person corrected it: the outline shows what was read. */
  corrected: boolean;
};

function boxStyle([left, top, right, bottom]: ValueBox) {
  return {
    left: `${left * 100}%`,
    top: `${top * 100}%`,
    width: `${(right - left) * 100}%`,
    height: `${(bottom - top) * 100}%`,
  };
}

/** The picked value outlined on its page, with the other values of its row when it is not there. */
function Highlights({
  target,
  scale,
  scroller,
}: Readonly<{
  target: ViewerTarget;
  scale: number;
  scroller: React.RefObject<HTMLElement | null>;
}>) {
  const first = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    const [pages, mark] = [scroller.current, first.current?.getBoundingClientRect()];
    if (!pages || !mark) return;
    // Only the document moves: on a phone, the page stays on the value being typed.
    const view = pages.getBoundingClientRect();
    pages.scrollBy({
      left: mark.left + mark.width / 2 - view.left - view.width / 2,
      top: mark.top + mark.height / 2 - view.top - view.height / 2,
    });
  }, [target.pick, scale, scroller]);
  const found = target.check.box;
  return (found ? [found] : target.rowBoxes).map((box, index) => (
    <span
      key={box.join()}
      ref={index === 0 ? first : undefined}
      aria-hidden
      style={boxStyle(box)}
      className={cn(
        "pointer-events-none absolute rounded-sm outline-2 outline-offset-2",
        found ? "bg-accent/15 outline-accent" : "outline-dashed outline-warn",
      )}
    />
  ));
}

function TargetNote({ target }: Readonly<{ target: ViewerTarget }>) {
  const t = useTranslations("cases");
  const unconfirmed = !target.corrected && isUnconfirmed(target.check);
  let note = t("viewerFound");
  if (target.corrected) {
    note = t("viewerCorrected");
  } else if (unconfirmed) {
    note = t(unconfirmedMessage(target.check));
    if (target.rowBoxes.length > 0) note = `${note}. ${t("viewerRowOutlined")}`;
  } else if (!target.check.box) {
    note = t("viewerNoPlace");
  }
  return (
    <output className="flex flex-wrap items-center gap-x-2 gap-y-0.5 border-b border-line bg-panel px-3 py-2 text-xs">
      <StatusGlyph status={unconfirmed ? "warning" : "passed"} />
      <span className="text-ink-3">{target.name}</span>
      <span dir="auto" className="font-mono font-medium text-ink">
        {target.value}
      </span>
      <span className={unconfirmed ? "text-warn-ink" : "text-ink-2"}>{note}</span>
    </output>
  );
}

/** One document of the case, a page at a time, with the picked value outlined where it is printed. */
function DocumentPages({
  caseId,
  document,
  target,
  action,
}: Readonly<{
  caseId: string;
  document: SourceDocument;
  target: ViewerTarget | null;
  action?: React.ReactNode;
}>) {
  const t = useTranslations("cases");
  const fileQuery = useQuery({
    queryKey: ["case-document", caseId, document.id],
    queryFn: async ({ signal }) =>
      (await downloadCaseArtifact(caseId, document.id, { signal })) as Blob,
    staleTime: Number.POSITIVE_INFINITY,
    retry: (failures, error) => failures < 2 && isTransientApiError(error),
  });
  const isPdf = document.mime_type === "application/pdf";
  const url = `/api/core${getDownloadCaseArtifactUrl(caseId, document.id)}`;

  const [pages, setPages] = useState(1);
  const [drawn, setDrawn] = useState<number | null>(null);
  const [broken, setBroken] = useState(false);
  const [zoom, setZoom] = useState(0);
  const [wantedPage, setWantedPage] = useState(1);
  const [lastPick, setLastPick] = useState<string | null>(null);
  if (target && target.pick !== lastPick) {
    setLastPick(target.pick);
    if (target.page) setWantedPage(target.page);
  }
  const page = Math.min(wantedPage, pages);

  const scroller = useRef<HTMLElement>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const element = scroller.current;
    if (!element) return;
    const observer = new ResizeObserver(() => setWidth(element.clientWidth));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const scale = ZOOMS[zoom] ?? 1;
  const density = typeof window === "undefined" ? 1 : window.devicePixelRatio;
  const pixelWidth = Math.ceil((width * scale * density) / PIXEL_STEP) * PIXEL_STEP;

  function turn(next: number) {
    setWantedPage(next);
    scroller.current?.scrollTo({ top: 0 });
  }

  const failed = fileQuery.isError || broken;
  const ready = isPdf ? drawn !== null : drawn === 1;

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex h-10 shrink-0 items-center justify-between gap-2 border-b border-line bg-raised px-3">
        <div className="flex items-center gap-1 text-xs text-ink-2 tabular-nums">
          {pages > 1 ? (
            <>
              <Tooltip label={t("previousPage")}>
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-xs"
                  disabled={page <= 1}
                  onClick={() => turn(page - 1)}
                  aria-label={t("previousPage")}
                >
                  <ChevronLeft aria-hidden />
                </Button>
              </Tooltip>
              <Tooltip label={t("nextPage")}>
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-xs"
                  disabled={page >= pages}
                  onClick={() => turn(page + 1)}
                  aria-label={t("nextPage")}
                >
                  <ChevronRight aria-hidden />
                </Button>
              </Tooltip>
            </>
          ) : null}
          <span>{t("pageIndicator", { page, pages })}</span>
        </div>
        <div className="flex items-center gap-1">
          {action}
          <Tooltip label={t("viewerZoomOut")}>
            <Button
              type="button"
              variant="ghost"
              size="icon-xs"
              disabled={zoom === 0}
              onClick={() => setZoom(zoom - 1)}
              aria-label={t("viewerZoomOut")}
            >
              <ZoomOut aria-hidden />
            </Button>
          </Tooltip>
          <span className="w-9 text-center text-xs text-ink-3 tabular-nums">{scale * 100}%</span>
          <Tooltip label={t("viewerZoomIn")}>
            <Button
              type="button"
              variant="ghost"
              size="icon-xs"
              disabled={zoom === ZOOMS.length - 1}
              onClick={() => setZoom(zoom + 1)}
              aria-label={t("viewerZoomIn")}
            >
              <ZoomIn aria-hidden />
            </Button>
          </Tooltip>
          <Tooltip label={t("viewerDownload")}>
            <Button
              variant="ghost"
              size="icon-xs"
              render={
                <a
                  aria-label={t("viewerDownload")}
                  href={url}
                  download={`${document.id}.${fileExtension(document)}`}
                />
              }
            >
              <Download aria-hidden />
            </Button>
          </Tooltip>
        </div>
      </div>

      {target ? <TargetNote target={target} /> : null}

      <section
        ref={scroller}
        aria-label={t("viewerPages")}
        // oxlint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- arrow keys scroll it.
        tabIndex={0}
        className="min-h-0 flex-1 overflow-auto overscroll-contain bg-canvas outline-none focus-visible:shadow-[inset_0_0_0_2px_var(--focus)]"
      >
        {failed ? (
          <div className="flex h-full flex-col items-center justify-center gap-3 p-8 text-center">
            <p role="alert" className="max-w-sm text-[13px] text-ink-2">
              {t(broken ? "viewerBroken" : "viewerLoadFailed")}
            </p>
            {broken ? null : (
              <Button
                type="button"
                variant="secondary"
                size="sm"
                disabled={fileQuery.isFetching}
                onClick={() => void fileQuery.refetch()}
              >
                {t("retry")}
              </Button>
            )}
          </div>
        ) : (
          <div className="relative" style={{ width: `${scale * 100}%` }}>
            {ready ? null : (
              <div className="p-5">
                <Skeleton.Lines count={8} />
              </div>
            )}
            {isPdf && fileQuery.data ? (
              <PdfPage
                file={fileQuery.data}
                page={page}
                pixelWidth={pixelWidth}
                label={t("viewerPage", { page })}
                onOpen={setPages}
                onDraw={setDrawn}
                onError={() => setBroken(true)}
              />
            ) : null}
            {!isPdf && fileQuery.data ? (
              <PageImage
                file={fileQuery.data}
                label={t("viewerPage", { page: 1 })}
                onDraw={() => setDrawn(1)}
                onError={() => setBroken(true)}
              />
            ) : null}
            {target && drawn === page && target.page === page ? (
              <Highlights target={target} scale={scale} scroller={scroller} />
            ) : null}
          </div>
        )}
      </section>
    </div>
  );
}

function fileExtension({ mime_type: type }: SourceDocument) {
  return type.split("/").at(-1)?.replace("jpeg", "jpg") ?? "bin";
}

function PageImage({
  file,
  label,
  onDraw,
  onError,
}: Readonly<{ file: Blob; label: string; onDraw: () => void; onError: () => void }>) {
  const image = useRef<HTMLImageElement>(null);
  useEffect(() => {
    const url = URL.createObjectURL(file);
    if (image.current) image.current.src = url;
    return () => URL.revokeObjectURL(url);
  }, [file]);
  return (
    // oxlint-disable-next-line nextjs/no-img-element -- a private document, streamed by the API
    <img
      ref={image}
      alt={label}
      className="block h-auto w-full"
      onLoad={onDraw}
      onError={onError}
    />
  );
}

/** The case's documents. Picking a value shows the document and page that print it. */
export function DocumentViewer({
  caseId,
  documents,
  names,
  target,
  renderAction,
  addAction,
  onOpen,
}: Readonly<{
  caseId: string;
  documents: readonly SourceDocument[];
  /** What the values call each document, by its id. */
  names: ReadonlyMap<string, string>;
  target: ViewerTarget | null;
  /** What can be done with the document shown, in its toolbar. */
  renderAction?: (document: SourceDocument) => React.ReactNode;
  /** Adds a document to the case, beside the list of them. */
  addAction?: React.ReactNode;
  onOpen?: (documentId: string) => void;
}>) {
  const t = useTranslations("cases");
  // The document the reviewer opened, until they pick a value of another one.
  const [opened, setOpened] = useState<{ pick: string | undefined; id: string } | null>(null);
  const wanted = opened && opened.pick === target?.pick ? opened.id : target?.documentId;
  const document = documents.find(({ id }) => id === wanted) ?? documents[0];
  if (!document) return null;

  return (
    <section aria-label={t("viewerTitle")} className="flex h-full min-h-0 flex-col">
      {documents.length > 1 || addAction ? (
        <div className="flex shrink-0 items-center gap-1 overflow-x-auto border-b border-line bg-panel px-3 py-1.5">
          {documents.map(({ id }, index) => {
            const name = names.get(id);
            return (
              <Button
                key={id}
                type="button"
                variant={id === document.id ? "secondary" : "ghost"}
                size="xs"
                aria-pressed={id === document.id}
                onClick={() => {
                  setOpened({ pick: target?.pick, id });
                  onOpen?.(id);
                }}
              >
                {name ? documentLabel(name) : t("viewerDocument", { number: index + 1 })}
              </Button>
            );
          })}
          {addAction}
        </div>
      ) : null}
      <DocumentPages
        key={document.id}
        caseId={caseId}
        document={document}
        target={target?.documentId === document.id ? target : null}
        action={renderAction?.(document)}
      />
    </section>
  );
}
