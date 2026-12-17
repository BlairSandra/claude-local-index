import { getStructuredIndex } from "./structured-search";
import { searchVisualCatalog } from "./catalog-search";
import OAuthProvider from "@cloudflare/workers-oauth-provider";
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { McpAgent } from "agents/mcp";
import { z } from "zod";
import { GoogleHandler } from "./google-handler";

type Props = {
  name: string;
  email: string;
  accessToken: string;
  refreshToken: string;
};

export class MyMCP extends McpAgent<Env, Record<string, never>, Props> {
  server = new McpServer({
    name: "ClaudeLocalIndex Cloud",
    version: "0.1.0",
  });

  async init() {
    this.server.tool(
      "open_original_image",
      "Read the ORIGINAL JPEG or PNG pixels from Google Drive. Use a Google Drive file link or file ID. Return the actual image, not OCR or base64 text.",
      {
        file: z.string().min(10).describe("Google Drive image URL or file ID"),
      },
      async ({ file }) => {
        const error = (message: string) => ({
          content: [{ type: "text" as const, text: message }],
          isError: true,
        });

        const allowed = this.env.ALLOWED_GOOGLE_EMAIL?.trim().toLowerCase();

        if (!allowed || this.props?.email?.toLowerCase() !== allowed) {
          return error("Access denied: Google account is not authorized.");
        }

        const match = file.match(
          /(?:\/file\/d\/|[?&]id=)([A-Za-z0-9_-]{10,})/
        );

        const id = match
          ? match[1]
          : /^[A-Za-z0-9_-]{10,}$/.test(file.trim())
            ? file.trim()
            : null;

        if (!id) {
          return error("Invalid Google Drive image URL or file ID.");
        }

        if (!this.props?.refreshToken) {
          return error("Google authorization expired. Reconnect Claude.");
        }

        const refreshed = await fetch("https://oauth2.googleapis.com/token", {
          method: "POST",
          headers: { "Content-Type": "application/x-www-form-urlencoded" },
          body: new URLSearchParams({
            client_id: this.env.GOOGLE_CLIENT_ID,
            client_secret: this.env.GOOGLE_CLIENT_SECRET,
            refresh_token: this.props.refreshToken,
            grant_type: "refresh_token",
          }),
        });

        if (!refreshed.ok) {
          return error(`Google authorization needs renewal: HTTP ${refreshed.status}`);
        }

        const token = await refreshed.json() as {
          access_token?: string;
        };

        if (!token.access_token) {
          return error("Google did not return an access token.");
        }

        const auth = {
          Authorization: `Bearer ${token.access_token}`,
        };

        const endpoint =
          `https://www.googleapis.com/drive/v3/files/${encodeURIComponent(id)}`;

        const metaResponse = await fetch(
          endpoint + "?fields=id,name,mimeType,size,trashed",
          { headers: auth }
        );

        if (!metaResponse.ok) {
          return error(`Drive metadata failed: HTTP ${metaResponse.status}`);
        }

        const meta = await metaResponse.json() as {
          name: string;
          mimeType: string;
          size?: string;
          trashed?: boolean;
        };

        if (meta.trashed) {
          return error("File is in Google Drive trash.");
        }

        if (!["image/jpeg", "image/png"].includes(meta.mimeType)) {
          return error("Only JPEG and PNG originals are supported.");
        }

        const MAX_BYTES = 10 * 1024 * 1024;

        if (Number(meta.size || 0) > MAX_BYTES) {
          return error("Original image is larger than 10 MB.");
        }

        const response = await fetch(endpoint + "?alt=media", {
          headers: auth,
        });

        if (!response.ok) {
          return error(`Image download failed: HTTP ${response.status}`);
        }

        const length = Number(response.headers.get("content-length") || 0);

        if (length > MAX_BYTES) {
          return error("Image download exceeds the 10 MB limit.");
        }

        const bytes = new Uint8Array(await response.arrayBuffer());

        if (bytes.length > MAX_BYTES) {
          return error("Original image exceeds the 10 MB limit.");
        }

        let base64 = "";
        const chunkSize = 24576;

        for (let i = 0; i < bytes.length; i += chunkSize) {
          const chunk = bytes.subarray(i, i + chunkSize);
          base64 += btoa(String.fromCharCode(...chunk));
        }

        return {
          content: [
            {
              type: "text" as const,
              text: `Original Google Drive image: ${meta.name}`,
            },
            {
              type: "image" as const,
              data: base64,
              mimeType: meta.mimeType,
            },
          ],
        };
      }
    );


    // ClaudeLocalIndex V2: optional, read-only StructuredIndex lookup.
    // Intentionally separate from search_images and open_original_image.
    this.server.tool(
      "get_image_structure",
      "Read saved OCR/Vision StructuredIndex for an image found via search_images, without sending original image pixels. Start with mode=summary; use detailed for all detected content or select sections to page. Transcription is model-derived, not pixel-verified; keep uncertainties explicit. Only open original pixels if the user specifically requests visual inspection.",
      {
        image_name: z.string().min(5).max(240),
        mode: z.enum(["summary", "detailed"]).default("summary"),
        section: z.enum(["all", "tables", "graphs", "formulas", "diagrams", "text_blocks", "uncertainties", "regions"]).default("all"),
        offset: z.number().int().min(0).max(100000).default(0),
        page_size: z.number().int().min(1).max(100).default(15),
      },
      async ({ image_name, mode, section, offset, page_size }) => {
        const fail = (message: string) => ({
          content: [{ type: "text" as const, text: message }],
          isError: true,
        });
        const allowed = this.env.ALLOWED_GOOGLE_EMAIL?.trim().toLowerCase();
        if (!allowed || this.props?.email?.toLowerCase() !== allowed) {
          return fail("Google account not authorized.");
        }
        if (!this.props?.refreshToken) {
          return fail("Google refresh token missing; reconnect Google OAuth.");
        }
        const refreshed = await fetch("https://oauth2.googleapis.com/token", {
          method: "POST",
          headers: { "Content-Type": "application/x-www-form-urlencoded" },
          body: new URLSearchParams({
            client_id: this.env.GOOGLE_CLIENT_ID,
            client_secret: this.env.GOOGLE_CLIENT_SECRET,
            refresh_token: this.props.refreshToken,
            grant_type: "refresh_token",
          }),
        });
        if (!refreshed.ok) return fail(`Google authorization needs renewal: HTTP ${refreshed.status}`);
        const token = (await refreshed.json()) as { access_token?: string };
        if (!token.access_token) return fail("No Google access token.");
        try {
          const result = await getStructuredIndex(token.access_token, image_name, mode, section, offset, page_size);
          return { content: [{ type: "text" as const, text: JSON.stringify(result) }] };
        } catch (error) {
          return fail(`StructuredIndex lookup failed: ${error instanceof Error ? error.message : "unknown error"}`);
        }
      },
    );

    // Search the existing Google Drive VisualCatalog before opening original pixels.
    this.server.tool(
      "search_images",
      "Find indexed photos by short Russian/English query, date or content using VisualCatalog. For text reconstruction, pass the returned file_name to get_image_structure (summary then detailed), without opening original image pixels. Google Drive original image IDs are optional and used only when the user explicitly asks to inspect pixels.",
      {
        query: z.string().min(2).max(250),
        limit: z.number().int().min(1).max(10).default(5),
      },
      async ({ query, limit }) => {
        const fail = (message: string) => ({
          content: [{ type: "text" as const, text: message }],
          isError: true,
        });
        const allowed = this.env.ALLOWED_GOOGLE_EMAIL?.trim().toLowerCase();
        if (!allowed || this.props?.email?.toLowerCase() !== allowed) {
          return fail("Google account not authorized.");
        }
        if (!this.props?.refreshToken) {
          return fail("Google refresh token missing; reconnect Google OAuth.");
        }
        const refreshed = await fetch("https://oauth2.googleapis.com/token", {
          method: "POST",
          headers: { "Content-Type": "application/x-www-form-urlencoded" },
          body: new URLSearchParams({
            client_id: this.env.GOOGLE_CLIENT_ID,
            client_secret: this.env.GOOGLE_CLIENT_SECRET,
            refresh_token: this.props.refreshToken,
            grant_type: "refresh_token",
          }),
        });
        if (!refreshed.ok) return fail(`Google authorization needs renewal: HTTP ${refreshed.status}`);
        const token = (await refreshed.json()) as { access_token?: string };
        if (!token.access_token) return fail("No Google access token.");
        try {
          const result = await searchVisualCatalog(token.access_token, query, limit);
          return { content: [{ type: "text" as const, text: JSON.stringify(result) }] };
        } catch (error) {
          return fail(`VisualCatalog search failed: ${error instanceof Error ? error.message : "unknown error"}`);
        }
      },
    );

  }
}

export default new OAuthProvider({
  apiHandler: MyMCP.serve("/mcp"),
  apiRoute: "/mcp",
  authorizeEndpoint: "/authorize",
  clientRegistrationEndpoint: "/register",
  defaultHandler: GoogleHandler as any,
  tokenEndpoint: "/token",
});