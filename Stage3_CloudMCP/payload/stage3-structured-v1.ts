/**
 * Stage 3 / ClaudeLocalIndex StructuredIndex V1 cloud reader.
 * Read-only Google Drive: discovers Stage 2 sidecar JSON by its exact filename
 * pattern. Does not fetch original image pixels or depend on STRUCTURED_CATALOG.md.
 */

type DriveItem = {
  id: string;
  name: string;
  modifiedTime?: string;
  size?: string;
};

type DriveList = { files?: DriveItem[]; nextPageToken?: string };

type V1Document = {
  schema_version?: string;
  generator?: string;
  source?: { image_name_reported?: string | null; [key: string]: unknown };
  summary?: Record<string, unknown>;
  tables?: unknown[];
  graphs?: unknown[];
  formulas?: unknown[];
  diagrams?: unknown[];
  text_blocks?: unknown[];
  uncertainties?: unknown[];
  regions?: unknown[];
  parser_warnings?: unknown[];
  quality_limits?: unknown[];
};

export type V1Section = "all" | "tables" | "graphs" | "formulas" | "diagrams" | "text_blocks" | "uncertainties" | "regions";

function driveLiteral(value: string): string {
  return value.replace(/\\/g, "\\\\").replace(/'/g, "\\'");
}

async function listSidecars(accessToken: string, imageName: string): Promise<DriveItem[]> {
  const q = `name contains '${driveLiteral(imageName)}' and trashed = false`;
  let pageToken: string | undefined;
  const results: DriveItem[] = [];
  for (let page = 0; page < 4; page++) {
    const params = new URLSearchParams({
      q,
      pageSize: "100",
      fields: "nextPageToken,files(id,name,modifiedTime,size)",
    });
    if (pageToken) params.set("pageToken", pageToken);
    const response = await fetch(`https://www.googleapis.com/drive/v3/files?${params}`, {
      headers: { Authorization: `Bearer ${accessToken}` },
    });
    if (!response.ok) throw new Error(`StructuredIndex Drive lookup HTTP ${response.status}`);
    const data = (await response.json()) as DriveList;
    results.push(...(data.files ?? []));
    pageToken = data.nextPageToken;
    if (!pageToken) break;
  }
  if (pageToken) throw new Error("Too many candidate sidecars; refusing incomplete lookup");
  const prefix = `${imageName}__`;
  const suffix = "__structured_index_v1.json";
  return results.filter((file) => {
    if (!file.name.startsWith(prefix) || !file.name.endsWith(suffix)) return false;
    const hash = file.name.slice(prefix.length, file.name.length - suffix.length);
    return /^[a-f0-9]{16}$/i.test(hash);
  });
}

async function readSidecar(accessToken: string, file: DriveItem): Promise<V1Document> {
  const MAX_BYTES = 450_000;
  if (Number(file.size ?? 0) > MAX_BYTES) throw new Error("StructuredIndex JSON exceeds safe read limit");
  const response = await fetch(
    `https://www.googleapis.com/drive/v3/files/${encodeURIComponent(file.id)}?alt=media`,
    { headers: { Authorization: `Bearer ${accessToken}` } },
  );
  if (!response.ok) throw new Error(`StructuredIndex JSON read HTTP ${response.status}`);
  const raw = await response.text();
  if (raw.length > MAX_BYTES) throw new Error("StructuredIndex JSON exceeds safe read limit");
  const parsed: unknown = JSON.parse(raw);
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error("StructuredIndex JSON root must be an object");
  }
  const doc = parsed as V1Document;
  if (doc.schema_version !== "1.0.0" || !doc.source || !doc.summary) {
    throw new Error("Unsupported or invalid StructuredIndex V1 JSON schema");
  }
  return doc;
}

const SECTIONS: Exclude<V1Section, "all">[] = [
  "tables", "graphs", "formulas", "diagrams", "text_blocks", "uncertainties", "regions",
];

function arrayField(doc: V1Document, field: Exclude<V1Section, "all">): unknown[] {
  const value = doc[field];
  return Array.isArray(value) ? value : [];
}

/** Returns null if no V1 sidecar exists, so legacy format can still be read. */
export async function getStructuredV1(
  accessToken: string,
  imageName: string,
  mode: "summary" | "detailed",
  section: V1Section = "all",
  offset = 0,
  pageSize = 15,
): Promise<Record<string, unknown> | null> {
  const candidates = await listSidecars(accessToken, imageName);
  if (!candidates.length) return null;
  candidates.sort((a, b) => (b.modifiedTime ?? "").localeCompare(a.modifiedTime ?? "") || a.id.localeCompare(b.id));
  const file = candidates[0];
  if (!file) throw new Error("StructuredIndex candidate unexpectedly absent");
  const doc = await readSidecar(accessToken, file);
  const reported = doc.source?.image_name_reported;
  if (reported && reported !== imageName) throw new Error("StructuredIndex source image name mismatch");
  const counts = Object.fromEntries(SECTIONS.map((key) => [key, arrayField(doc, key).length]));
  const common = {
    found: true,
    image_name: imageName,
    mode,
    schema_version: "1.0.0",
    sidecar_file: file.name,
    model_derived_not_pixel_verified: true,
    caution: "Reproduces the saved recognition result, NOT pixel-verified original. Keep unclear, inferred and cropped information labeled; do not invent missing content. Original image is not loaded by this tool.",
    summary: doc.summary,
    section_counts: counts,
    parser_warnings: Array.isArray(doc.parser_warnings) ? doc.parser_warnings : [],
    quality_limits: Array.isArray(doc.quality_limits) ? doc.quality_limits : [],
  };
  if (mode === "summary") {
    return { ...common, source: doc.source, first_uncertainties: arrayField(doc, "uncertainties").slice(0, 3) };
  }
  if (section !== "all") {
    const data = arrayField(doc, section);
    return {
      ...common,
      section,
      offset,
      page_size: pageSize,
      total_items: data.length,
      next_offset: offset + pageSize < data.length ? offset + pageSize : null,
      items: data.slice(offset, offset + pageSize),
    };
  }
  // All user-facing content, no truncation or invented values. "regions" repeats the
  // fields in the typed lists, so it is available separately through section paging.
  const payload: Record<string, unknown> = {
    ...common,
    source: doc.source,
    tables: arrayField(doc, "tables"),
    graphs: arrayField(doc, "graphs"),
    formulas: arrayField(doc, "formulas"),
    diagrams: arrayField(doc, "diagrams"),
    text_blocks: arrayField(doc, "text_blocks"),
    uncertainties: arrayField(doc, "uncertainties"),
  };
  if (JSON.stringify(payload).length > 75_000) {
    return {
      ...common,
      detailed_requires_paging: true,
      message: "Detailed content exceeds 75k characters. Request each section with section=tables/graphs/formulas/diagrams/text_blocks/uncertainties and offset/page_size; no source information was silently truncated.",
    };
  }
  return payload;
}
