"use client";

import type { PDFDocumentProxy } from "pdfjs-dist/legacy/build/pdf.mjs";
import { useEffect, useRef, useState } from "react";
import { drawPage, openPdf } from "./pdf";

/** One page of a PDF, as wide as its parent and drawn at `pixelWidth`. */
export default function PdfPage({
  file,
  page,
  pixelWidth,
  label,
  onOpen,
  onDraw,
  onError,
}: Readonly<{
  file: Blob;
  page: number;
  pixelWidth: number;
  label: string;
  onOpen: (pages: number) => void;
  /** `page` is on the screen. Until then the page before it still is. */
  onDraw: (page: number) => void;
  onError: () => void;
}>) {
  const host = useRef<HTMLDivElement>(null);
  const [pdf, setPdf] = useState<PDFDocumentProxy | null>(null);

  useEffect(() => {
    let current = true;
    let close = () => {};
    async function open() {
      const data = await file.arrayBuffer();
      if (!current) return;
      const task = openPdf(data);
      close = () => void task.destroy();
      const opened = await task.promise;
      if (!current) return;
      setPdf(opened);
      onOpen(opened.numPages);
    }
    open().catch(() => {
      if (current) onError();
    });
    return () => {
      current = false;
      close();
      setPdf(null);
    };
    // oxlint-disable-next-line react-hooks/exhaustive-deps -- the callbacks are state setters
  }, [file]);

  useEffect(() => {
    if (!pdf || pixelWidth === 0) return;
    let current = true;
    let cancel = () => {};
    async function draw(document: PDFDocumentProxy) {
      const proxy = await document.getPage(page);
      if (!current) return;
      const { canvas, task } = drawPage(proxy, pixelWidth);
      cancel = () => task.cancel();
      await task.promise;
      if (!current) return;
      canvas.className = "block h-auto w-full";
      host.current?.replaceChildren(canvas);
      onDraw(page);
    }
    draw(pdf).catch(() => {
      if (current) onError();
    });
    return () => {
      current = false;
      cancel();
    };
    // oxlint-disable-next-line react-hooks/exhaustive-deps -- the callbacks are state setters
  }, [pdf, page, pixelWidth]);

  return <figure ref={host} aria-label={label} />;
}
