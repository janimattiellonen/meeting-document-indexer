import createClient from "openapi-fetch";

import type { components, paths } from "./schema";

// Relative URLs: the dev server proxies /api to the backend (vite.config.ts).
// The API refuses changes without the X-Meeting-Indexer header, so that another web page open in the same
// browser can't make them: it can post a form to the API, but it can't add a header.
export const api = createClient<paths>({ baseUrl: "", headers: { "X-Meeting-Indexer": "1" } });

export type MeetingHit = components["schemas"]["MeetingHit"];
export type TopicHit = components["schemas"]["TopicHit"];
export type TextHit = components["schemas"]["TextHit"];
export type MeetingSummary = components["schemas"]["MeetingSummary"];
export type MeetingView = components["schemas"]["MeetingView"];
export type TopicView = components["schemas"]["TopicView"];
export type AttendeeView = components["schemas"]["AttendeeView"];
export type MeetingType = MeetingHit["meeting_type"];
export type PersonSummary = components["schemas"]["PersonSummary"];
export type PersonResponse = components["schemas"]["PersonResponse"];
export type Board = components["schemas"]["Board"];
export type BoardMember = components["schemas"]["BoardMember"];
export type BoardYear = components["schemas"]["BoardYear"];
export type Role = components["schemas"]["Role"];
export type Batch = components["schemas"]["Batch"];
export type BatchFile = components["schemas"]["BatchFile"];
export type BatchIndexing = components["schemas"]["BatchIndexing"];
export type FileIndexing = components["schemas"]["FileIndexing"];
export type BatchSummary = components["schemas"]["BatchSummary"];
export type FileChanges = components["schemas"]["FileChanges"];
export type UploadWarning = components["schemas"]["UploadWarning"];
export type UploadKind = NonNullable<BatchFile["fields"]["kind"]>;
export type UploadProblem = BatchFile["problems"][number];

export function documentUrl(documentId: number, page?: number | null): string {
  const url = `/api/documents/${documentId}/file`;
  return page ? `${url}#page=${page}` : url;
}

/** An uploaded PDF: the copy waiting in the preview, and once saved, the one in the documents folder. */
export function uploadPdfUrl(batchId: string, fileId: number): string {
  return `/api/uploads/${batchId}/files/${fileId}/pdf`;
}

/** Throws a 404/500 Response so the route's ErrorBoundary shows it. */
export function orThrow<T>(result: { data?: T; error?: unknown; response: Response }): T {
  if (result.data === undefined) {
    throw new Response(result.response.statusText, { status: result.response.status });
  }
  return result.data;
}
