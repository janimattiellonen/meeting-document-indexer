import { type KeyboardEvent, type ReactNode, useEffect, useState } from "react";
import { Form, Link, redirect, useFetcher, useFetchers, useNavigation, useRevalidator } from "react-router";

import {
  api,
  type Batch,
  type BatchFile,
  type FileIndexing,
  orThrow,
  type UploadWarning,
  uploadPdfUrl,
} from "~/api/client";
import { formatDateTime } from "~/lib/format";
import {
  canResume,
  changeErrorMessage,
  confirmErrorMessage,
  FILE_STATUSES,
  type FileStatus,
  fieldHint,
  fileCount,
  fileStatus,
  INDEXING_STATUSES,
  indexErrorMessage,
  indexingNote,
  indexingSummary,
  type IndexingStatus,
  isBatchId,
  isIndexing,
  pageCount,
  parseFileChanges,
  problemMessage,
  resumeLabel,
  saveBlocker,
  statusSummary,
  UPLOAD_KINDS,
  warningMessage,
} from "~/lib/uploads";

import type { Route } from "./+types/upload-batch";

export function meta({ loaderData }: Route.MetaArgs) {
  const title = loaderData ? `Lisäys ${formatDateTime(loaderData.batch.created_at)}` : "Lisäys";
  return [{ title: `${title} – Pöytäkirjat` }];
}

export async function clientLoader({ params }: Route.ClientLoaderArgs) {
  if (!isBatchId(params.batchId)) {
    throw new Response("Not found", { status: 404 });
  }
  const response = await api.GET("/api/uploads/{batch_id}", {
    params: { path: { batch_id: params.batchId } },
  });
  return { batch: orThrow(response) };
}

// The file forms and the save, discard and resume buttons post here. The loader then reloads the whole batch,
// because a change to one file can change another's warnings or suggested number.
export async function clientAction({ params, request }: Route.ClientActionArgs) {
  const formData = await request.formData();
  const intent = formData.get("intent");
  if (intent === "index") {
    const { response } = await api.POST("/api/uploads/{batch_id}/index", {
      params: { path: { batch_id: params.batchId } },
    });
    return response.ok ? null : { error: indexErrorMessage(response.status) };
  }
  if (intent === "confirm") {
    const { response, error } = await api.POST("/api/uploads/{batch_id}/confirm", {
      params: { path: { batch_id: params.batchId } },
    });
    return response.ok ? null : { error: confirmErrorMessage(response.status, error) };
  }
  if (intent === "discard") {
    const { response } = await api.DELETE("/api/uploads/{batch_id}", {
      params: { path: { batch_id: params.batchId } },
    });
    return response.ok ? redirect("/lisaa") : { error: changeErrorMessage(response.status) };
  }

  const path = { batch_id: params.batchId, file_id: Number(formData.get("fileId")) };
  const { response } =
    intent === "remove"
      ? await api.DELETE("/api/uploads/{batch_id}/files/{file_id}", { params: { path } })
      : await api.PATCH("/api/uploads/{batch_id}/files/{file_id}", {
          params: { path },
          body: parseFileChanges(formData),
        });
  return response.ok ? null : { error: changeErrorMessage(response.status) };
}

export default function UploadBatch(props: Route.ComponentProps) {
  // key: a link to another batch (a file that's in both) opens that batch with its own first file selected.
  return (
    <BatchPage
      key={props.loaderData.batch.id}
      batch={props.loaderData.batch}
      error={props.actionData?.error ?? null}
    />
  );
}

type BatchPageProps = {
  batch: Batch;
  error: string | null;
};

function BatchPage(props: BatchPageProps) {
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const files = props.batch.files;
  // The first file until one is chosen, and again when the chosen one is removed.
  const selected = files.find((file) => file.id === selectedId) ?? files.at(0);
  const confirmedAt = props.batch.confirmed_at;
  const editable = confirmedAt === null;
  const summary = indexingSummary(props.batch);
  useReloadWhile(isIndexing(props.batch));

  return (
    <div className="space-y-6">
      <Link to="/lisaa" className="text-sm text-stone-500 hover:underline">
        ← Lisää pöytäkirjoja
      </Link>
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">
            Lisäys {formatDateTime(props.batch.created_at)}
          </h1>
          <p className="mt-1 text-stone-600 dark:text-stone-400">
            {[fileCount(files.length), statusSummary(files, !editable)].filter(Boolean).join(" · ")}
          </p>
          {confirmedAt === null ? (
            <p className="mt-1 text-sm text-stone-500">
              {saveBlocker(files) ??
                "Valmiit tiedostot tallennetaan pöytäkirjakansioon ja indeksoidaan. Ohitettavia ei tallenneta."}
            </p>
          ) : (
            <p className="mt-1 text-sm text-stone-500">Tallennettu {formatDateTime(confirmedAt)}.</p>
          )}
          {summary && (
            <p role="status" className="mt-1 text-sm">
              {summary}
            </p>
          )}
        </div>
        {editable && (
          <div className="flex flex-wrap items-center gap-2">
            <DiscardButton />
            <SaveButton files={files} />
          </div>
        )}
        {canResume(props.batch) && <ResumeButton label={resumeLabel(props.batch)} />}
      </header>
      {props.error && (
        <p role="alert" className="text-red-700 dark:text-red-400">
          {props.error}
        </p>
      )}

      {selected ? (
        <div className="grid gap-8 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)]">
          <ol className="space-y-3">
            {files.map((file) => (
              <li key={file.id}>
                <FileCard
                  file={file}
                  selected={file.id === selected.id}
                  editable={editable}
                  onSelect={setSelectedId}
                />
              </li>
            ))}
          </ol>
          <PdfPanel batchId={props.batch.id} file={selected} gone={!editable && !selected.ready} />
        </div>
      ) : (
        <p className="text-stone-600 dark:text-stone-400">Lisäyksessä ei ole enää tiedostoja.</p>
      )}
    </div>
  );
}

type SaveButtonProps = {
  files: BatchFile[];
};

/** Disabled while a file needs fixing, and while a change is still being saved: it would be filed without it. */
function SaveButton(props: SaveButtonProps) {
  const navigation = useNavigation();
  const changing = useFetchers().some((fetcher) => fetcher.state !== "idle");
  const saving = navigation.formData?.get("intent") === "confirm";

  return (
    <Form method="post">
      <button
        type="submit"
        name="intent"
        value="confirm"
        disabled={saveBlocker(props.files) !== null || changing || saving}
        className={primaryButton}
      >
        {saving ? "Tallennetaan…" : "Tallenna ja indeksoi"}
      </button>
    </Form>
  );
}

type ResumeButtonProps = {
  label: string;
};

/** Queues the batch for indexing again: after a stop or a restart, or to retry the files that failed. */
function ResumeButton(props: ResumeButtonProps) {
  const navigation = useNavigation();
  const queuing = navigation.formData?.get("intent") === "index";

  return (
    <Form method="post">
      <button type="submit" name="intent" value="index" disabled={queuing} className={primaryButton}>
        {props.label}
      </button>
    </Form>
  );
}

/** Reloads the batch every 5 s while the worker has it, so the page shows how indexing is going. */
function useReloadWhile(active: boolean) {
  const { revalidate } = useRevalidator();

  useEffect(() => {
    if (!active) {
      return;
    }
    const timer = setInterval(() => void revalidate(), RELOAD_INTERVAL_MS);
    return () => clearInterval(timer);
  }, [active, revalidate]);
}

function DiscardButton() {
  const [confirming, setConfirming] = useState(false);

  if (!confirming) {
    return (
      <button type="button" onClick={() => setConfirming(true)} className={secondaryButton}>
        Hylkää lisäys
      </button>
    );
  }
  return (
    <Form method="post" className="flex flex-wrap items-center gap-2 text-sm">
      <span>Hylätäänkö lisäys ja sen tiedostot?</span>
      <button
        type="submit"
        name="intent"
        value="discard"
        className="rounded-md bg-red-700 px-3 py-1.5 font-medium text-white hover:bg-red-800"
      >
        Hylkää
      </button>
      <button type="button" onClick={() => setConfirming(false)} className={secondaryButton}>
        Peruuta
      </button>
    </Form>
  );
}

type FileCardProps = {
  file: BatchFile;
  selected: boolean;
  editable: boolean;
  onSelect: (fileId: number) => void;
};

function useFieldFetcher(fileId: number, field: string) {
  return useFetcher<typeof clientAction>({ key: `file-${fileId}-${field}` });
}

/** A file with its fields. Each change is saved as it's made: a select or checkbox at once, text on leaving. */
function FileCard(props: FileCardProps) {
  // One fetcher per field, and one for removing: a new submit interrupts the same fetcher's earlier one, so
  // a date saved on blur must not share a fetcher with the select clicked right after it.
  const saveFetchers = {
    kind: useFieldFetcher(props.file.id, "kind"),
    meeting_date: useFieldFetcher(props.file.id, "meeting_date"),
    number: useFieldFetcher(props.file.id, "number"),
    organizing: useFieldFetcher(props.file.id, "organizing"),
  };
  const fetcher = useFieldFetcher(props.file.id, "remove");
  const allFetchers = [fetcher, ...Object.values(saveFetchers)];
  const saving = allFetchers.some((f) => f.state !== "idle");
  // Only the latest save's error: an old one would otherwise outlive a later save that worked.
  const [lastField, setLastField] = useState<keyof typeof saveFetchers | "remove">("remove");
  const error = (lastField === "remove" ? fetcher : saveFetchers[lastField]).data?.error;
  const fields = props.file.fields;
  const date = fields.meeting_date ?? "";
  const number = fields.number ?? "";
  const organizingHint = fieldHint(props.file, "organizing");

  function save(field: keyof typeof saveFetchers, value: string) {
    setLastField(field);
    saveFetchers[field].submit(
      { intent: "change", fileId: props.file.id, [field]: value },
      { method: "post" },
    );
  }

  return (
    // onFocus: editing a file's fields shows its PDF.
    <article
      onFocus={() => props.onSelect(props.file.id)}
      aria-busy={saving}
      className={`rounded-lg border p-4 ${
        props.selected
          ? "border-amber-400 bg-amber-50 dark:border-amber-600 dark:bg-amber-950/40"
          : "border-stone-200 bg-white dark:border-stone-800 dark:bg-stone-900"
      }`}
    >
      <div className="flex items-baseline justify-between gap-3">
        <button
          type="button"
          onClick={() => props.onSelect(props.file.id)}
          title={props.file.original_name}
          className="min-w-0 truncate text-left font-medium hover:underline"
        >
          {props.file.original_name}
        </button>
        {props.file.indexing ? (
          <IndexingBadge status={props.file.indexing.status} />
        ) : (
          <StatusBadge status={fileStatus(props.file, !props.editable)} />
        )}
      </div>
      <p className="mt-0.5 text-xs text-stone-500">
        {props.file.page_count === null ? "Sivumäärä ei tiedossa" : pageCount(props.file.page_count)}
        {saving && " · Tallennetaan…"}
      </p>

      {/* key on each input: show the server's value again after a save, e.g. a number proposed for a new date */}
      <fieldset disabled={!props.editable} className="mt-3 grid gap-3 sm:grid-cols-2">
        <Field label="Laji" hint={fieldHint(props.file, "kind")}>
          <select
            key={fields.kind ?? ""}
            defaultValue={fields.kind ?? ""}
            onChange={(e) => save("kind", e.currentTarget.value)}
            className={input}
          >
            <option value="">Valitse…</option>
            {Object.entries(UPLOAD_KINDS).map(([kind, label]) => (
              <option key={kind} value={kind}>
                {label}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Päivämäärä" hint={fieldHint(props.file, "meeting_date")}>
          <input
            type="date"
            key={date}
            defaultValue={date}
            onBlur={(e) => {
              if (e.currentTarget.value !== date) {
                save("meeting_date", e.currentTarget.value);
              }
            }}
            onKeyDown={blurOnEnter}
            className={input}
          />
        </Field>
        {fields.kind === "board" && (
          <>
            <Field label="Numero" hint={fieldHint(props.file, "number")}>
              <input
                type="text"
                key={number}
                defaultValue={number}
                maxLength={20}
                placeholder="esim. 4/2026"
                onBlur={(e) => {
                  if (e.currentTarget.value.trim() !== number) {
                    save("number", e.currentTarget.value);
                  }
                }}
                onKeyDown={blurOnEnter}
                className={input}
              />
            </Field>
            <label className="flex items-center gap-2 self-end pb-2 text-sm">
              <input
                type="checkbox"
                key={String(fields.organizing)}
                defaultChecked={fields.organizing}
                onChange={(e) => save("organizing", String(e.currentTarget.checked))}
              />
              Järjestäytymiskokous
              {organizingHint && <Hint>{organizingHint}</Hint>}
            </label>
          </>
        )}
      </fieldset>

      <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
        <dt className="text-stone-500">Otsikko</dt>
        <dd>{props.file.title ?? "–"}</dd>
        <dt className="text-stone-500">Polku</dt>
        <dd className="break-all">{props.file.rel_path ?? "–"}</dd>
      </dl>
      {props.file.indexing && <IndexingNote indexing={props.file.indexing} />}

      {props.file.problems.length > 0 && (
        <ul className="mt-3 space-y-1 text-sm text-red-700 dark:text-red-400">
          {props.file.problems.map((problem) => (
            <li key={problem}>{problemMessage(problem)}</li>
          ))}
        </ul>
      )}
      {props.file.warnings.length > 0 && (
        <ul className="mt-3 space-y-1 text-sm text-amber-800 dark:text-amber-300">
          {props.file.warnings.map((warning) => (
            <li key={warning.code}>
              <WarningNote warning={warning} confirmed={!props.editable} onSelect={props.onSelect} />
            </li>
          ))}
        </ul>
      )}
      {error && (
        <p role="alert" className="mt-3 text-sm text-red-700 dark:text-red-400">
          {error}
        </p>
      )}

      {props.editable && (
        <fetcher.Form method="post" className="mt-3" onSubmit={() => setLastField("remove")}>
          <input type="hidden" name="fileId" value={props.file.id} />
          <button type="submit" name="intent" value="remove" className="text-sm text-stone-500 underline">
            Poista lisäyksestä
          </button>
        </fetcher.Form>
      )}
    </article>
  );
}

type StatusBadgeProps = {
  status: FileStatus;
};

function StatusBadge(props: StatusBadgeProps) {
  return (
    <span className={`shrink-0 rounded-full px-2 py-0.5 text-xs font-medium ${STATUS_STYLES[props.status]}`}>
      {FILE_STATUSES[props.status]}
    </span>
  );
}

type IndexingBadgeProps = {
  status: IndexingStatus;
};

function IndexingBadge(props: IndexingBadgeProps) {
  return (
    <span
      className={`shrink-0 rounded-full px-2 py-0.5 text-xs font-medium ${INDEXING_STYLES[props.status]}`}
    >
      {INDEXING_STATUSES[props.status]}
    </span>
  );
}

type IndexingNoteProps = {
  indexing: FileIndexing;
};

/** How long indexing took or has taken, with a link to the meeting once indexed, or why it failed. */
function IndexingNote(props: IndexingNoteProps) {
  const note = indexingNote(props.indexing);
  const meetingId = props.indexing.meeting_id;
  const failed = props.indexing.status === "failed" || props.indexing.status === "timed_out";

  if (note === null && meetingId === null) {
    return null;
  }
  return (
    <p
      className={`mt-3 text-sm ${failed ? "text-red-700 dark:text-red-400" : "text-stone-600 dark:text-stone-400"}`}
    >
      {note}{" "}
      {meetingId !== null && (
        <Link to={`/kokoukset/${meetingId}`} className="underline">
          Avaa kokous
        </Link>
      )}
    </p>
  );
}

type FieldProps = {
  label: string;
  hint: string | null;
  children: ReactNode;
};

function Field(props: FieldProps) {
  return (
    <label className="block text-sm">
      <span className="text-stone-500">{props.label}</span>
      {props.hint && <Hint>{props.hint}</Hint>}
      {props.children}
    </label>
  );
}

type HintProps = {
  children: ReactNode;
};

function Hint(props: HintProps) {
  return <span className="ml-2 text-xs text-stone-400">{props.children}</span>;
}

type WarningNoteProps = {
  warning: UploadWarning;
  confirmed: boolean;
  onSelect: (fileId: number) => void;
};

/** The warning, with a link to the meeting, file or batch it repeats. */
function WarningNote(props: WarningNoteProps) {
  const meetingId = props.warning.meeting_id;
  const fileId = props.warning.file_id;
  const batchId = props.warning.batch_id;

  return (
    <>
      {props.warning.skips && (
        <span className="font-medium">{props.confirmed ? "Ohitettu" : "Ohitetaan"}: </span>
      )}
      {warningMessage(props.warning)}{" "}
      {meetingId != null && (
        <Link to={`/kokoukset/${meetingId}`} className="underline">
          Avaa kokous
        </Link>
      )}
      {fileId != null && (
        <button type="button" onClick={() => props.onSelect(fileId)} className="underline">
          Näytä tiedosto
        </button>
      )}
      {batchId != null && (
        <Link to={`/lisaa/${batchId}`} className="underline">
          Avaa lisäys
        </Link>
      )}
    </>
  );
}

type PdfPanelProps = {
  batchId: string;
  file: BatchFile;
  // The batch is saved and the file was left out, so its uploaded copy has been deleted.
  gone: boolean;
};

function PdfPanel(props: PdfPanelProps) {
  const url = uploadPdfUrl(props.batchId, props.file.id);

  if (props.gone) {
    return (
      <aside className="rounded-lg border border-stone-200 p-4 text-sm text-stone-600 lg:sticky lg:top-4 lg:self-start dark:border-stone-800 dark:text-stone-400">
        Ohitettua tiedostoa ei tallennettu, joten sitä ei voi enää näyttää.
      </aside>
    );
  }
  return (
    <aside className="space-y-2 lg:sticky lg:top-4 lg:self-start">
      <div className="flex items-baseline justify-between gap-2 text-sm">
        <span className="truncate text-stone-500" title={props.file.original_name}>
          {props.file.original_name}
        </span>
        <a href={url} target="_blank" rel="noreferrer" className="shrink-0 underline">
          Avaa uuteen välilehteen
        </a>
      </div>
      <iframe
        key={url}
        src={url}
        title={`Esikatselu: ${props.file.original_name}`}
        className="h-[80vh] w-full rounded-lg border border-stone-200 bg-white dark:border-stone-800"
      />
    </aside>
  );
}

/** Enter in a text field saves it, the same as leaving the field. */
function blurOnEnter(e: KeyboardEvent<HTMLInputElement>) {
  if (e.key === "Enter") {
    e.currentTarget.blur();
  }
}

// While the worker has the batch. Indexing a document takes about 90 s, so this is often enough.
const RELOAD_INTERVAL_MS = 5000;

const input =
  "mt-1 block w-full rounded-md border border-stone-300 bg-white px-2 py-1.5 disabled:opacity-60 dark:border-stone-700 dark:bg-stone-900";
const primaryButton =
  "rounded-md bg-stone-900 px-4 py-1.5 text-sm font-medium text-white hover:bg-stone-700 disabled:opacity-50 dark:bg-stone-100 dark:text-stone-900 dark:hover:bg-stone-300";
const secondaryButton =
  "rounded-md border border-stone-300 px-3 py-1.5 text-sm font-medium hover:bg-stone-100 dark:border-stone-700 dark:hover:bg-stone-800";
const STATUS_STYLES: Record<FileStatus, string> = {
  ready: "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300",
  skipped: "bg-stone-200 text-stone-700 dark:bg-stone-800 dark:text-stone-300",
  fix: "bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-300",
  saved: "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300",
  not_saved: "bg-stone-200 text-stone-700 dark:bg-stone-800 dark:text-stone-300",
};
const INDEXING_STYLES: Record<IndexingStatus, string> = {
  waiting: "bg-stone-200 text-stone-700 dark:bg-stone-800 dark:text-stone-300",
  indexing: "bg-sky-100 text-sky-800 dark:bg-sky-950 dark:text-sky-300",
  indexed: "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300",
  no_text: "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300",
  failed: "bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-300",
  timed_out: "bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-300",
  pending: "bg-stone-200 text-stone-700 dark:bg-stone-800 dark:text-stone-300",
};
