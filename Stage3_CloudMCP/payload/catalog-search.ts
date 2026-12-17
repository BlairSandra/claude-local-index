// ClaudeLocalIndex search tool - isolated, read-only Google Drive catalog search.
// Google OAuth security and token management are handled by the caller.

type DriveFile = {
  id: string;
  name: string;
  mimeType?: string;
  size?: string;
};

type DriveFileList = {
  nextPageToken?: string;
  files?: DriveFile[];
};

type CatalogEntry = {
  fileName: string;
  indexFile: string;
  keywords: string;
  aliases: string;
  description: string;
};

type SearchResult = {
  file_name: string;
  date: string | null;
  match_score: number;
  description: string;
  index_file: string;
  original_drive_ids: string[];
  original_available: boolean;
};

function escapeDriveLiteral(value: string): string {
  return value.replace(/\\/g, "\\\\").replace(/'/g, "\\'");
}

async function driveList(token: string, query: string, pageToken?: string): Promise<DriveFileList> {
  const params = new URLSearchParams({
    q: query,
    pageSize: "1000",
    fields: "nextPageToken,files(id,name,mimeType,size)",
  });
  if (pageToken) params.set("pageToken", pageToken);
  const resp = await fetch(`https://www.googleapis.com/drive/v3/files?${params}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!resp.ok) throw new Error(`Google Drive list returned HTTP ${resp.status}`);
  return (await resp.json()) as DriveFileList;
}

async function readCatalog(token: string, id: string): Promise<string> {
  const resp = await fetch(`https://www.googleapis.com/drive/v3/files/${encodeURIComponent(id)}?alt=media`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!resp.ok) throw new Error(`Catalog download returned HTTP ${resp.status}`);
  const text = await resp.text();
  if (text.length > 500000) throw new Error("Catalog part exceeds safe size limit");
  return text;
}

function parseCatalog(markdown: string): CatalogEntry[] {
  const chunks = markdown.split(/^###\s+/m).slice(1);
  const entries: CatalogEntry[] = [];
  for (const chunk of chunks) {
    const first = chunk.match(/^([^\r\n]+)/);
    const source = chunk.match(/^Source:\s*([^\r\n]+)/m);
    if (!first || !source) continue;
    const indexFile = source[1].trim();
    if (!indexFile.endsWith(".md")) continue;
    entries.push({
      fileName: first[1].trim(),
      indexFile,
      keywords: chunk.match(/^Keywords:\s*([^\r\n]*)/m)?.[1]?.trim() ?? "",
      aliases: chunk.match(/^Aliases:\s*([^\r\n]*)/m)?.[1]?.trim() ?? "",
      description: chunk.match(/^Description:\s*([^\r\n]*)/m)?.[1]?.trim() ?? "",
    });
  }
  return entries;
}

const STOPWORDS = new Set([
  "найди", "найти", "найдите", "покажи", "открой", "фотографию", "фотографиях",
  "фотография", "фото", "картинку", "картинка", "изображение", "изображения",
  "снимок", "мне", "мою", "этой", "этот", "моей", "для", "это", "там", "где",
  "был", "была", "есть", "ещё", "пожалуйста", "по", "на", "со", "из", "и", "с",
  "the", "a", "an", "my", "find", "photo", "image", "picture", "show", "please", "of", "with",
]);

const GROUPS: Array<{ query: string[]; vocabulary: string[] }> = [
  { query: ["доск", "whiteboard", "board"], vocabulary: ["whiteboard", "blackboard", "доск", "handwritten", "hand-drawn"] },
  { query: ["статист", "statistics", "statistic"], vocabulary: ["statistics", "statistical", "frequency", "contingency", "математ", "math", "calculation", "distribution", "гистограмм"] },
  { query: ["таблиц", "table", "spreadsheet", "таблич"], vocabulary: ["table", "rows", "columns", "таблиц", "grid", "cell"] },
  { query: ["график", "гистограмм", "диаграмм", "chart", "graph", "histogram"], vocabulary: ["histogram", "graph", "chart", "bar", "гистограмм", "диаграмм"] },
  { query: ["формул", "formula", "equation"], vocabulary: ["formula", "equation", "формул", "fractions", "fraction"] },
  { query: ["учебн", "план", "curriculum", "course", "subject", "семестр"], vocabulary: ["curriculum", "academic", "course", "semester", "study plan", "учебн", "предмет", "кредит"] },
  { query: ["правил", "шанырак", "шаңырақ", "клуб", "одене", "oidene"], vocabulary: ["rules", "club", "martial", "shanyrak", "шаңырақ", "ойдене", "oidene", "gi"] },
  { query: ["скриншот", "screensho", "экран"], vocabulary: ["screenshot", "computer screen", "interface", "экран", "скриншот"] },
];

function localISODate(timeZone: string, dayOffset: number): string {
  // Date parts are obtained in the selected time zone; arithmetic runs on date-only UTC.
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone, year: "numeric", month: "2-digit", day: "2-digit",
  }).formatToParts(new Date());
  const get = (kind: string) => Number(parts.find((p) => p.type === kind)?.value);
  const date = new Date(Date.UTC(get("year"), get("month") - 1, get("day") + dayOffset));
  return date.toISOString().slice(0, 10);
}

function queryDate(text: string, zone: string): string | null {
  const absolute = text.match(/\b(20\d{2})[-./](\d{2})[-./](\d{2})\b/);
  if (absolute) return `${absolute[1]}-${absolute[2]}-${absolute[3]}`;
  if (text.includes("позавчера") || text.includes("day before yesterday")) return localISODate(zone, -2);
  if (text.includes("вчера") || text.includes("yesterday")) return localISODate(zone, -1);
  if (text.includes("сегодня") || text.includes("today")) return localISODate(zone, 0);
  return null;
}

function entryDate(entry: CatalogEntry): string | null {
  const match = (entry.fileName + " " + entry.aliases).match(/(20\d{2})[-_](\d{2})[-_](\d{2})/);
  if (match) return `${match[1]}-${match[2]}-${match[3]}`;
  const compact = entry.fileName.match(/(20\d{2})(\d{2})(\d{2})/);
  if (compact) return `${compact[1]}-${compact[2]}-${compact[3]}`;
  return null;
}

function scoreEntry(entry: CatalogEntry, query: string, date: string | null): number {
  const entryDay = entryDate(entry);
  if (date && entryDay !== date) return -1;
  const q = query.toLowerCase();
  const filename = entry.fileName.toLowerCase();
  const description = entry.description.toLowerCase();
  const keywords = entry.keywords.toLowerCase();
  const aliases = entry.aliases.toLowerCase();
  let score = date ? 15 : 0;
  let matched = 0;

  for (const group of GROUPS) {
    if (!group.query.some((word) => q.includes(word))) continue;
    const matches = (field: string) => group.vocabulary.some((word) => field.includes(word));
    if (matches(description)) { score += 7; matched++; }
    else if (matches(keywords)) { score += 5; matched++; }
    else if (matches(aliases)) { score += 1; matched++; } // Some aliases are noisy.
  }

  const tokens = q.match(/[\p{L}\p{N}]+/gu) ?? [];
  for (const word of tokens) {
    if (word.length < 3 || STOPWORDS.has(word) || /^20\d{2}$/.test(word)) continue;
    if (word.startsWith("вчера") || word.startsWith("сегодня") || word.startsWith("позавчера")) continue;
    if (filename.includes(word)) { score += 7; matched++; }
    else if (description.includes(word)) { score += 3; matched++; }
    else if (keywords.includes(word)) { score += 2; matched++; }
    // Generic aliases don't count as independent evidence.
  }
  return matched ? score : (date ? 1 : -1);
}

async function originalIds(token: string, filename: string): Promise<string[]> {
  // Only return IDs of original image files; never use the Markdown ID as a JPG ID.
  const names = [filename];
  const ids: string[] = [];
  for (const name of names) {
    const q = `name = '${escapeDriveLiteral(name)}' and trashed = false`;
    const found = await driveList(token, q);
    for (const file of found.files ?? []) {
      if (["image/jpeg", "image/png", "image/webp"].includes(file.mimeType ?? "")) ids.push(file.id);
    }
  }
  return Array.from(new Set(ids)).slice(0, 4);
}

export async function searchVisualCatalog(
  accessToken: string,
  query: string,
  limit: number,
  timeZone = "Asia/Kuala_Lumpur",
): Promise<{ query: string; date_filter: string | null; scanned_catalogs: number; results: SearchResult[]; note: string }> {
  const date = queryDate(query.toLowerCase(), timeZone);
  const catalogQuery = "name contains 'VISUAL_CATALOG_' and trashed = false";
  let pageToken: string | undefined;
  const catalogs: DriveFile[] = [];
  for (let page = 0; page < 3; page++) {
    const data = await driveList(accessToken, catalogQuery, pageToken);
    catalogs.push(...(data.files ?? []).filter((f) => /^VISUAL_CATALOG_\d+\.md$/i.test(f.name)));
    pageToken = data.nextPageToken;
    if (!pageToken) break;
  }
  catalogs.sort((a, b) => a.name.localeCompare(b.name));
  if (catalogs.length > 60) throw new Error("More than 60 catalogs; add catalog pagination before searching");
  if (!catalogs.length) return {
    query, date_filter: date, scanned_catalogs: 0, results: [],
    note: "VisualCatalog files were not found in this Google Drive account.",
  };

  const entries = new Map<string, CatalogEntry>();
  for (let offset = 0; offset < catalogs.length; offset += 4) {
    const group = catalogs.slice(offset, offset + 4);
    const markdowns = await Promise.all(group.map((c) => readCatalog(accessToken, c.id)));
    for (const markdown of markdowns) {
      for (const item of parseCatalog(markdown)) entries.set(item.fileName, item);
    }
  }

  const ranked = Array.from(entries.values())
    .map((item) => ({ item, score: scoreEntry(item, query, date) }))
    .filter((x) => x.score >= 0)
    .sort((a, b) => b.score - a.score || a.item.fileName.localeCompare(b.item.fileName))
    .slice(0, limit);

  const results: SearchResult[] = [];
  for (const { item, score } of ranked) {
    const ids = await originalIds(accessToken, item.fileName);
    results.push({
      file_name: item.fileName,
      date: entryDate(item),
      match_score: score,
      description: item.description.slice(0, 400),
      index_file: item.indexFile,
      original_drive_ids: ids,
      original_available: ids.length > 0,
    });
  }
  return {
    query,
    date_filter: date,
    scanned_catalogs: catalogs.length,
    results,
    note: results.length
      ? "For token-efficient reconstruction, call get_image_structure with a result file_name and mode=summary/detailed. Do not automatically call open_original_image: its pixels are needed only when explicitly requested. Relevance scores are not accuracy probabilities."
      : "No matching image. Date filtering is strict; try another date or different description.",
  };
}
