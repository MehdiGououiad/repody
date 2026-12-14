import {
  type PDFDocumentLoadingTask,
  type PDFPageProxy,
  GlobalWorkerOptions,
  getDocument,
} from "pdfjs-dist/legacy/build/pdf.mjs";

// The bundler emits each `new URL(..., import.meta.url)` as a static file of the app.
GlobalWorkerOptions.workerSrc = new URL(
  "pdfjs-dist/legacy/build/pdf.worker.min.mjs",
  import.meta.url,
).toString();

/** The decoders scanned pages need. pdf.js asks for other files (CJK maps, fonts): it has fallbacks. */
const DECODERS: Record<string, string> = {
  "jbig2.wasm": new URL("pdfjs-dist/wasm/jbig2.wasm", import.meta.url).toString(),
  "openjpeg.wasm": new URL("pdfjs-dist/wasm/openjpeg.wasm", import.meta.url).toString(),
  "qcms_bg.wasm": new URL("pdfjs-dist/wasm/qcms_bg.wasm", import.meta.url).toString(),
};

class DecoderFactory {
  async fetch({ filename }: { filename: string }): Promise<Uint8Array> {
    const url = DECODERS[filename];
    if (!url) throw new Error(`${filename} is not shipped with the app.`);
    const response = await fetch(url);
    if (!response.ok) throw new Error(`${filename}: HTTP ${response.status}`);
    return new Uint8Array(await response.arrayBuffer());
  }
}

/** Opens a PDF in pdf.js's worker. Destroy the task when done: it frees the worker. */
export function openPdf(data: ArrayBuffer): PDFDocumentLoadingTask {
  return getDocument({ data, BinaryDataFactory: DecoderFactory, useWorkerFetch: false });
}

// Safari refuses a canvas over 16.7 million pixels.
const MAX_CANVAS_PIXELS = 16_000_000;

/** Draws one page on a new canvas, `width` pixels wide. */
export function drawPage(page: PDFPageProxy, width: number) {
  const size = page.getViewport({ scale: 1 });
  const scale = Math.min(
    width / size.width,
    Math.sqrt(MAX_CANVAS_PIXELS / (size.width * size.height)),
  );
  const viewport = page.getViewport({ scale });
  const canvas = document.createElement("canvas");
  canvas.width = Math.floor(viewport.width);
  canvas.height = Math.floor(viewport.height);
  return { canvas, task: page.render({ canvas, viewport }) };
}
