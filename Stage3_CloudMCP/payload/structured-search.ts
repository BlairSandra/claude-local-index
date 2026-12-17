import { getStructuredV1, type V1Section } from "./stage3-structured-v1";
/**
 * ClaudeLocalIndex V2: read-only, on-demand StructuredIndex access.
 * Does not edit/write Drive files; Google OAuth is performed by the caller.
 * All indexed transcription data is UNVERIFIED against the original pixels.
 */

type DriveItem = {
  id: string;
  name: string;
  modifiedTime?: string;
  mimeType?: string;
  size?: string;
};

type DriveList = { files?: DriveItem[]; nextPageToken?: string };

type IndexedDocument = {
  schema_version?: string;
  source_image_name?: string;
  document_type?: string | null;
  layout_description?: string | null;
  tables?: Array<Record<string, unknown>>;
  graphs_diagrams?: Array<Record<string, unknown>>;
  formulas?: Array<Record<string, unknown>>;
  unclear_or_cropped?: string | null;
  other_visual_details?: string | null;
  ocr_vision_conflicts?: Array<Record<string, unknown>>;
  quality_warnings?: string[];
  verification?: { original_pixels_compared?: boolean; [name: string]: unknown };
};

type StructuredMode = "summary" | "detailed";

function escapedDriveName(name: string): string {
  return name.replace(/\\/g, "\\\\").replace(/'/g, "\\'");
}

async function listDriveFiles(accessToken: string, q: string): Promise<DriveItem[]> {
  const params = new URLSearchParams({
    q,
    pageSize: "100",
    fields: "nextPageToken,files(id,name,modifiedTime,mimeType,size)",
  });
  const res = await fetch(`https://www.googleapis.com/drive/v3/files?${params.toString()}`, {
    headers: { Authorization: `Bearer ${accessToken}` },
  });
  if (!res.ok) throw new Error(`Google Drive lookup HTTP ${res.status}`);
  const data = (await res.json()) as DriveList;
  if (data.nextPageToken) throw new Error("Too many matching Drive files; refusing ambiguous lookup");
  return data.files ?? [];
}

async function readDriveText(accessToken: string, id: string, maxSize: number): Promise<string> {
  const res = await fetch(
    `https://www.googleapis.com/drive/v3/files/${encodeURIComponent(id)}?alt=media`,
    { headers: { Authorization: `Bearer ${accessToken}` } },
  );
  if (!res.ok) throw new Error(`Google Drive file read HTTP ${res.status}`);
  const text = await res.text();
  if (text.length > maxSize) throw new Error("Structured index exceeds safe size limit");
  return text;
}

function findExactSidecar(catalog: string, imageName: string): string | null {
  // V1 STRUCTURED_CATALOG.md columns: Filename | Structured data | Description
  for (const line of catalog.split(/\r?\n/)) {
    if (!line.includes(" | `") || line.startsWith("---")) continue;
    const columns = line.split(" | ");
    if (columns.length < 3 || columns[0]?.trim() !== imageName) continue;
    const sidecar = columns[1]?.trim().match(/^`([^`]+\.json)`$/i);
    if (sidecar?.[1]) return sidecar[1];
  }
  return null;
}

function trunc(text: unknown, max = 450): string | null {
  if (typeof text !== "string" || !text.trim()) return null;
  return text.length <= max ? text : text.slice(0, max) + " [TRUNCATED]";
}

export async function getStructuredIndex(
  accessToken: string,
  imageName: string,
  mode: StructuredMode,
  section: V1Section = "all",
  offset = 0,
  pageSize = 15,
): Promise<Record<string, unknown>> {
  if (!/\.(?:png|jpe?g|webp|bmp|tiff?)$/i.test(imageName) || imageName.length > 240 || /[\r\n]/.test(imageName)) {
    throw new Error("Provide one exact image filename including its extension");
  }
  // New Stage 2 StructuredIndex V1 sidecars are self-discoverable in Drive.
  // Legacy STRUCTURED_CATALOG.md remains a read-only fallback.
  const current = await getStructuredV1(accessToken, imageName, mode, section, offset, pageSize);
  if (current) return current;
  if (section !== "all") return {
    found: false, image_name: imageName,
    message: "No Stage 2 V1 sidecar; section paging is only supported for V1. Try mode=summary for legacy indexes.",
  };
  const catalogs = await listDriveFiles(accessToken, "name = 'STRUCTURED_CATALOG.md' and trashed = false");
  if (!catalogs.length) return {
    found: false,
    image_name: imageName,
    message: "STRUCTURED_CATALOG.md is not yet synced to Drive. Existing search_images and open_original_image remain usable.",
  };
  // Prefer the freshest if an old duplicated catalog exists.
  catalogs.sort((a, b) => (b.modifiedTime ?? "").localeCompare(a.modifiedTime ?? ""));
  const latestCatalog = catalogs[0];
  if (!latestCatalog) throw new Error("Structured catalog unexpectedly missing");
  const catalog = await readDriveText(accessToken, latestCatalog.id, 800_000);
  const sidecar = findExactSidecar(catalog, imageName);
  if (!sidecar) return {
    found: false,
    image_name: imageName,
    message: "Image absent from the current StructuredIndex. Do not infer it was not indexed elsewhere.",
  };
  const matches = await listDriveFiles(accessToken, `name = '${escapedDriveName(sidecar)}' and trashed = false`);
  const file = matches.filter((f) => f.name === sidecar)
    .sort((a, b) => (b.modifiedTime ?? "").localeCompare(a.modifiedTime ?? ""))[0];
  if (!file) return {
    found: false,
    image_name: imageName,
    message: "Sidecar is listed but its JSON has not yet synced. Use open_original_image if necessary.",
  };
  const raw = await readDriveText(accessToken, file.id, 450_000);
  const doc = JSON.parse(raw) as IndexedDocument;
  if (doc.source_image_name !== imageName) throw new Error("StructuredIndex filename mismatch");
  const tables = Array.isArray(doc.tables) ? doc.tables : [];
  const graphs = Array.isArray(doc.graphs_diagrams) ? doc.graphs_diagrams : [];
  const formulas = Array.isArray(doc.formulas) ? doc.formulas : [];
  const warnings = Array.isArray(doc.quality_warnings) ? doc.quality_warnings : [];
  const common = {
    found: true,
    image_name: imageName,
    mode,
    model_derived_not_pixel_verified: true,
    note: "OCR/Qwen-derived indexing only. For exact handwritten values, chart geometry, colours or uncertainty, open the original image via open_original_image.",
    document_type: trunc(doc.document_type, 250),
    table_count: tables.length,
    table_kinds: tables.map((t) => String(t.kind ?? "unknown")).slice(0, 12),
    graph_count: graphs.length,
    formula_count: formulas.length,
    warning_count: warnings.length,
    warning_types: warnings.slice(0, 12).map((w) => trunc(w, 150)),
    unclear_or_cropped: trunc(doc.unclear_or_cropped, mode === "summary" ? 300 : 1000),
  };
  if (mode === "summary") return common;
  const payload = {
    ...common,
    layout_description: trunc(doc.layout_description, 900),
    tables: tables.slice(0, 12).map((table) => ({
      kind: table.kind ?? "unknown",
      column_headers: table.column_headers ?? [],
      row_labels: table.row_labels ?? [],
      row_count: table.row_count ?? null,
      rows: Array.isArray(table.rows) ? table.rows.slice(0, 150) : [],
      raw_table_description: trunc(table.raw_table_description, 2400),
      notes: trunc(table.notes, 450),
    })),
    graphs_diagrams: graphs.slice(0, 12).map((graph) => ({
      kind: graph.kind ?? "unknown",
      section: graph.section ?? null,
      axes: graph.axes ?? null,
      cropped: graph.cropped ?? null,
      bar_heights_described: graph.bar_heights_described ?? null,
      description: trunc(graph.description, 1800),
    })),
    formulas: formulas.slice(0, 35).map((f) => ({ text: trunc(f.model_text, 350), status: f.status ?? null })),
    ocr_vision_conflicts: (doc.ocr_vision_conflicts ?? []).slice(0, 12),
  };
  const encoded = JSON.stringify(payload);
  if (encoded.length > 28_000) return {
    ...common,
    too_large_for_detailed_response: true,
    note: "Detailed index too large for safe MCP output; open original JPG or read selected Markdown instead.",
  };
  return payload;
}
