import type {
  Batch,
  BatchFile,
  BatchIndexing,
  FileChanges,
  FileIndexing,
  UploadKind,
  UploadProblem,
  UploadWarning,
} from "~/api/client";

// From the generated API schema: a kind added to the backend fails typecheck until it has a label here.
// The order is the order of the kind select.
export const UPLOAD_KINDS: Record<UploadKind, string> = {
  board: "Hallituksen kokous",
  board_extraordinary: "Ylimääräinen hallituksen kokous",
  spring_general: "Kevätkokous",
  autumn_general: "Syyskokous",
  extraordinary: "Ylimääräinen yhdistyksen kokous",
};

/**
 * In preview, what happens to a file when the batch is saved: a skipped file doesn't need fixing, because it's
 * left out either way. Once saved, what happened to it: "saved" or "not_saved".
 */
export type FileStatus = "ready" | "skipped" | "fix" | "saved" | "not_saved";

export const FILE_STATUSES: Record<FileStatus, string> = {
  ready: "Valmis",
  skipped: "Ohitetaan",
  fix: "Korjattavaa",
  saved: "Tallennettu",
  not_saved: "Ohitettu",
};

export function fileStatus(file: BatchFile, confirmed: boolean): FileStatus {
  if (confirmed) {
    return file.ready ? "saved" : "not_saved";
  }
  if (file.warnings.some((warning) => warning.skips)) {
    return "skipped";
  }
  return file.ready ? "ready" : "fix";
}

/** "valmiina 2 · ohitetaan 1": how many files are in each status, leaving out the empty ones. */
export function statusSummary(files: BatchFile[], confirmed: boolean): string {
  const counts: Record<FileStatus, number> = { ready: 0, skipped: 0, fix: 0, saved: 0, not_saved: 0 };
  for (const file of files) {
    counts[fileStatus(file, confirmed)] += 1;
  }
  const parts: [string, number][] = [
    ["valmiina", counts.ready],
    ["ohitetaan", counts.skipped],
    ["korjattavaa", counts.fix],
    ["tallennettu", counts.saved],
    ["ohitettu", counts.not_saved],
  ];
  return parts
    .filter(([, count]) => count > 0)
    .map(([label, count]) => `${label} ${count}`)
    .join(" · ");
}

/** Why the batch can't be saved yet; null when it can. */
export function saveBlocker(files: BatchFile[]): string | null {
  const statuses = files.map((file) => fileStatus(file, false));
  if (statuses.includes("fix")) {
    return "Korjaa tai poista korjattavat tiedostot ennen tallentamista.";
  }
  if (!statuses.includes("ready")) {
    return "Lisäyksessä ei ole tallennettavia tiedostoja.";
  }
  return null;
}

export type IndexingStatus = FileIndexing["status"];

export const INDEXING_STATUSES: Record<IndexingStatus, string> = {
  waiting: "Odottaa",
  indexing: "Indeksoidaan",
  indexed: "Indeksoitu",
  no_text: "Ei tekstiä",
  failed: "Epäonnistui",
  timed_out: "Aikakatkaisu",
  pending: "Ei indeksoitu",
};

/** While the worker has the batch, queued, blocked or running. The page reloads it until then. */
export function isIndexing(batch: Batch): boolean {
  return batch.indexing !== null && ACTIVE.includes(batch.indexing.state);
}

/** The batch can be queued again: files are still pending, or failed or timed out, and the worker hasn't it. */
export function canResume(batch: Batch): boolean {
  return !isIndexing(batch) && filedIndexing(batch).some((indexing) => !COMPLETED.includes(indexing.status));
}

/** "Jatka indeksointia" while files are still pending; "Yritä uudelleen" when only failed ones are left. */
export function resumeLabel(batch: Batch): string {
  return filedIndexing(batch).some((indexing) => indexing.status === "pending")
    ? "Jatka indeksointia"
    : "Yritä uudelleen";
}

/** How the batch's indexing is going, as a sentence; null for a batch with nothing filed. */
export function indexingSummary(batch: Batch): string | null {
  if (batch.indexing === null) {
    return null;
  }
  const filed = filedIndexing(batch);
  switch (batch.indexing.state) {
    case "queued":
      return "Odottaa indeksointia.";
    case "blocked":
      return "Odottaa, että komentoriviltä käynnistetty indeksointi (mi index) päättyy.";
    case "running": {
      const finished = filed.filter((indexing) => FINISHED.includes(indexing.status)).length;
      return `Indeksoidaan: ${finished}/${filed.length} valmiina, ${timeLeftText(timeLeft(filed))}.`;
    }
    case "stopped":
      return STOP_REASONS[batch.indexing.reason ?? "error"];
    case "interrupted":
      return "Indeksointi keskeytyi ennen kuin kaikki tiedostot oli indeksoitu, esimerkiksi koska palvelin pysäytettiin.";
    case "done": {
      const failed = filed.filter((indexing) => FAILED.includes(indexing.status)).length;
      return failed === 0
        ? "Kaikki tallennetut tiedostot on indeksoitu."
        : `Indeksointi on valmis, mutta ${fileCount(failed)} epäonnistui.`;
    }
  }
}

/**
 * Seconds left: the files waiting and the rest of the one being indexed, at the average time of the batch's
 * files indexed so far, or 90 s per document before the first is done.
 */
export function timeLeft(files: FileIndexing[]): number {
  const took = files.flatMap((indexing) =>
    indexing.status === "indexed" && indexing.seconds !== null ? [indexing.seconds] : [],
  );
  const perDocument =
    took.length > 0 ? took.reduce((sum, seconds) => sum + seconds, 0) / took.length : SECONDS_PER_DOCUMENT;
  const waiting = files.filter((indexing) => indexing.status === "waiting").length;
  const current = files.find((indexing) => indexing.status === "indexing");
  const currentLeft = current ? Math.max(perDocument - (current.seconds ?? 0), 0) : 0;
  return waiting * perDocument + currentLeft;
}

/** "noin 3 min jäljellä", or "alle minuutti jäljellä". */
export function timeLeftText(seconds: number): string {
  return seconds < 60 ? "alle minuutti jäljellä" : `noin ${Math.round(seconds / 60)} min jäljellä`;
}

/** 80 -> "1 min 20 s", 45 -> "45 s". */
export function formatSeconds(seconds: number): string {
  const whole = Math.round(seconds);
  const minutes = Math.floor(whole / 60);
  return minutes === 0 ? `${whole} s` : `${minutes} min ${whole % 60} s`;
}

/** What to say about a filed file's indexing beyond its status; null when there's nothing to add. */
export function indexingNote(indexing: FileIndexing): string | null {
  switch (indexing.status) {
    case "indexing":
      return `Indeksointi on kestänyt ${formatSeconds(indexing.seconds ?? 0)}.`;
    case "indexed":
      return indexing.seconds === null ? null : `Indeksointi kesti ${formatSeconds(indexing.seconds)}.`;
    case "no_text":
      return "Tiedostossa ei ole tekstiä, joten siitä ei saatu kokouksen tietoja. Se on luultavasti skannattu.";
    case "failed":
      return `Indeksointi epäonnistui: ${indexing.error ?? "tuntematon virhe"}`;
    case "timed_out":
      return "Indeksointi ei valmistunut aikarajassa.";
    case "waiting":
    case "pending":
      return null;
  }
}

export function fileCount(count: number): string {
  return count === 1 ? "1 tiedosto" : `${count} tiedostoa`;
}

export function pageCount(count: number): string {
  return count === 1 ? "1 sivu" : `${count} sivua`;
}

export function problemMessage(problem: UploadProblem): string {
  return PROBLEMS[problem];
}

/** The warning as a sentence. The page adds the link to the meeting, file or batch it names. */
export function warningMessage(warning: UploadWarning): string {
  switch (warning.code) {
    case "same_file":
      return warning.meeting_id ? "Sama tiedosto on jo indeksoitu." : "Sama tiedosto on jo lisätty aiemmin.";
    case "same_file_in_batch":
      return "Sama tiedosto on tässä lisäyksessä jo aiemmin.";
    case "same_meeting":
      return warning.meeting_id
        ? "Sama kokous on jo indeksoitu."
        : "Sama kokous on jo lisätty, ja se odottaa indeksointia.";
    case "same_meeting_in_batch":
      return "Toinen tämän lisäyksen tiedosto on sama kokous.";
    case "path_exists":
      return "Tällä polulla on jo tiedosto.";
    case "in_other_batch":
      return "Sama tiedosto on myös toisessa keskeneräisessä lisäyksessä. Se tallennetaan siitä lisäyksestä, joka vahvistetaan ensin.";
  }
}

/** "tunnistettu" while a field has the value read from the file, "ehdotus" for a proposed number. */
export function fieldHint(file: BatchFile, field: Field): string | null {
  if (field === "number" && file.number_suggested) {
    return "ehdotus";
  }
  const value = file.fields[field];
  return value && value === file.detected[field] ? "tunnistettu" : null;
}

export function isBatchId(value: string): boolean {
  return BATCH_ID.test(value);
}

/**
 * The fields a file's form sent, as changes for the API. A field the form didn't send keeps its value, and an
 * empty one is cleared. Send only the changed field: a number sent counts as typed in, and stops following
 * the date as a suggestion.
 */
export function parseFileChanges(formData: FormData): FileChanges {
  const changes: FileChanges = {};
  const kind = formData.get("kind");
  if (typeof kind === "string") {
    changes.kind = isUploadKind(kind) ? kind : null;
  }
  const meetingDate = formData.get("meeting_date");
  if (typeof meetingDate === "string") {
    changes.meeting_date = ISO_DATE.test(meetingDate) ? meetingDate : null;
  }
  const number = formData.get("number");
  if (typeof number === "string") {
    changes.number = number.trim() || null;
  }
  const organizing = formData.get("organizing");
  if (typeof organizing === "string") {
    changes.organizing = organizing === "true";
  }
  return changes;
}

/** The chosen files. With none chosen, a browser still sends one empty, nameless file. */
export function chosenFiles(formData: FormData): File[] {
  return formData.getAll("files").filter((value): value is File => value instanceof File && value.size > 0);
}

/** Why the API refused an upload. It keeps none of the files then, not even the valid ones. */
export function uploadErrorMessage(status: number, error: unknown): string {
  if (isRejectedUpload(error)) {
    const problem = error.detail.reason === "too_large" ? "on yli 50 Mt" : "ei ole PDF-tiedosto";
    return `${error.detail.file} ${problem}. Yhtään tiedostoa ei otettu vastaan.`;
  }
  return `Tiedostojen lähetys ei onnistunut (virhe ${status}).`;
}

/** Why the confirmation failed. A 409 is either a batch already saved or a file that has lost its staged copy. */
export function confirmErrorMessage(status: number, error?: unknown): string {
  if (status === 409 && hasReason(error, "staged_file_missing")) {
    return "Joidenkin tiedostojen esikatselukopio puuttuu. Poista ne ja tallenna uudelleen.";
  }
  switch (status) {
    case 404:
      return "Lisäystä ei enää ole.";
    case 409:
      return "Lisäys on jo tallennettu.";
    case 422:
      return "Kaikkia tiedostoja ei voi vielä tallentaa. Korjaa tai poista korjattavat tiedostot.";
    default:
      return `Tallennus ei onnistunut (virhe ${status}).`;
  }
}

/** Why queuing the batch for indexing again failed. */
export function indexErrorMessage(status: number): string {
  switch (status) {
    case 404:
      return "Lisäystä ei enää ole.";
    case 409:
      return "Lisäystä ei ole vielä tallennettu.";
    default:
      return `Indeksoinnin käynnistys ei onnistunut (virhe ${status}).`;
  }
}

export function changeErrorMessage(status: number): string {
  switch (status) {
    case 404:
      return "Tiedostoa tai lisäystä ei enää ole.";
    case 409:
      return "Lisäys on jo tallennettu, joten sitä ei voi enää muuttaa.";
    case 422:
      return "Palvelin ei hyväksynyt arvoa.";
    default:
      return `Muutos ei onnistunut (virhe ${status}).`;
  }
}

type Field = keyof BatchFile["fields"];

// A normal document takes about this long, so it's the estimate until a file of the batch has been indexed.
const SECONDS_PER_DOCUMENT = 90;

const ACTIVE: BatchIndexing["state"][] = ["queued", "blocked", "running"];
const COMPLETED: IndexingStatus[] = ["indexed", "no_text"];
const FAILED: IndexingStatus[] = ["failed", "timed_out"];
const FINISHED: IndexingStatus[] = [...COMPLETED, ...FAILED];

const STOP_REASONS: Record<NonNullable<BatchIndexing["reason"]>, string> = {
  ollama: "Indeksointi pysähtyi, koska Ollama ei vastaa. Käynnistä Ollama ja jatka sitten indeksointia.",
  voikko:
    "Indeksointi ei alkanut, koska Voikkoa ei löydy. Asenna se komennolla brew install libvoikko ja jatka sitten indeksointia.",
  failures:
    "Indeksointi pysähtyi, koska useampi tiedosto epäonnistui peräkkäin. Vika on luultavasti muualla kuin tiedostoissa: katso syy indeksoinnin lokista (data/logs/) ja jatka sitten indeksointia.",
  error: "Indeksointi pysähtyi odottamattomaan virheeseen. Virhe näkyy palvelimen (mi serve) tulosteessa.",
};

type RejectedUpload = { detail: { reason: "not_pdf" | "too_large"; file: string } };

const PROBLEMS: Record<UploadProblem, string> = {
  kind_missing: "Valitse kokouksen laji.",
  date_missing: "Päivämäärä puuttuu.",
  date_implausible: "Päivämäärä ei voi olla ennen vuotta 2000 eikä yli kuukauden päässä.",
  number_missing: "Hallituksen kokoukselta puuttuu numero.",
  number_invalid: "Numeron pitää olla muotoa 4/2026.",
  number_year: "Numeron vuoden pitää olla kokouksen vuosi tai sitä seuraava.",
  organizing_number: "Järjestäytymiskokous on aina kauden kokous 1.",
};

const BATCH_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;

function isUploadKind(value: string): value is UploadKind {
  // hasOwn, not `in`: "toString" is in every object.
  return Object.hasOwn(UPLOAD_KINDS, value);
}

function filedIndexing(batch: Batch): FileIndexing[] {
  return batch.files.flatMap((file) => (file.indexing ? [file.indexing] : []));
}

function hasReason(error: unknown, reason: string): boolean {
  return (
    typeof error === "object" &&
    error !== null &&
    "detail" in error &&
    typeof error.detail === "object" &&
    error.detail !== null &&
    "reason" in error.detail &&
    error.detail.reason === reason
  );
}

function isRejectedUpload(error: unknown): error is RejectedUpload {
  if (typeof error !== "object" || error === null || !("detail" in error)) {
    return false;
  }
  const detail = error.detail;
  return typeof detail === "object" && detail !== null && "reason" in detail && "file" in detail;
}
