import fs from "fs";
import { API } from "./security-api";

/**
 * Normalized response surface mirroring the Playwright `APIResponse` shape so
 * specs can use `.status` / `.ok` consistently.
 *
 * Uses Node's global fetch under the hood (Playwright's APIRequestContext
 * multipart with Buffer contents is unreliable in this version).
 */
export type UploadOutcome = {
  ok: boolean;
  status: number;
  url: string;
  text(): Promise<string>;
  json(): Promise<unknown>;
};

/**
 * Node-side multipart upload against the FastAPI backend. Bearer-authenticated;
 * the browser cookie jar is untouched.
 */
export async function uploadBytes(
  token: string,
  collectionId: string,
  filePath: string,
  fileName: string,
  mimeType = "text/plain",
  classification = "internal",
): Promise<UploadOutcome> {
  const bytes = fs.readFileSync(filePath);
  const file = new File([bytes], fileName, { type: mimeType });
  const form = new FormData();
  form.append("collection_id", collectionId);
  form.append("classification", classification);
  form.append("file", file, fileName);
  const res = await fetch(`${API}/api/v1/documents/upload`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
    body: form,
  });
  const textPromise = res.text();
  const jsonPromise = async (): Promise<unknown> => JSON.parse(await textPromise) as unknown;
  return {
    ok: res.ok,
    status: res.status,
    url: res.url,
    text: () => textPromise,
    json: jsonPromise,
  };
}
