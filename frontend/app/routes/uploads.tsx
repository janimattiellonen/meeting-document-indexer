import { Form, Link, redirect, useNavigation } from "react-router";

import { api, type BatchSummary, orThrow } from "~/api/client";
import { formatDateTime } from "~/lib/format";
import { chosenFiles, fileCount, uploadErrorMessage } from "~/lib/uploads";

import type { Route } from "./+types/uploads";

export function meta() {
  return [{ title: "Lisää pöytäkirjoja – Pöytäkirjat" }];
}

export async function clientLoader() {
  return { batches: orThrow(await api.GET("/api/uploads")) };
}

export async function clientAction({ request }: Route.ClientActionArgs) {
  const files = chosenFiles(await request.formData());
  if (files.length === 0) {
    return { error: "Valitse vähintään yksi PDF-tiedosto." };
  }
  const upload = new FormData();
  for (const file of files) {
    upload.append("files", file);
  }
  const result = await api.POST("/api/uploads", {
    // The generated type can't describe a file, so the body is a placeholder and the files go as form data.
    body: { files: [] },
    bodySerializer: () => upload,
  });
  if (result.data) {
    return redirect(`/lisaa/${result.data.id}`);
  }
  return { error: uploadErrorMessage(result.response.status, result.error) };
}

export default function Uploads(props: Route.ComponentProps) {
  // Set from the submit until the preview has loaded: reading takes about a second per file.
  const sending = useNavigation().formData !== undefined;

  return (
    <div className="space-y-8">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">Lisää pöytäkirjoja</h1>
        <p className="mt-1 max-w-3xl text-stone-600 dark:text-stone-400">
          Valitse yksi tai useampi pöytäkirja PDF-tiedostona. Jokaisesta luetaan kokouksen laji, päivämäärä ja
          numero, ja niistä ehdotetaan otsikko ja paikka kansiossa. Voit tarkistaa ja korjata ne
          esikatselussa.
        </p>
      </header>

      <Form
        method="post"
        encType="multipart/form-data"
        className="flex flex-wrap items-center gap-4 rounded-xl border border-stone-200 bg-white p-5 dark:border-stone-800 dark:bg-stone-900"
      >
        <input
          type="file"
          name="files"
          accept=".pdf,application/pdf"
          multiple
          required
          aria-label="PDF-tiedostot"
          className="text-sm file:mr-3 file:rounded-md file:border file:border-stone-300 file:bg-stone-50 file:px-3 file:py-1.5 file:text-sm dark:file:border-stone-700 dark:file:bg-stone-800 dark:file:text-stone-100"
        />
        <button
          type="submit"
          disabled={sending}
          className="rounded-lg bg-stone-900 px-5 py-2.5 font-medium text-white hover:bg-stone-700 disabled:opacity-60 dark:bg-stone-100 dark:text-stone-900 dark:hover:bg-stone-300"
        >
          {sending ? "Luetaan tiedostoja…" : "Lähetä esikatseluun"}
        </button>
      </Form>
      {props.actionData && (
        <p role="alert" className="text-red-700 dark:text-red-400">
          {props.actionData.error}
        </p>
      )}

      <RecentBatches batches={props.loaderData.batches} />
    </div>
  );
}

type RecentBatchesProps = {
  batches: BatchSummary[];
};

function RecentBatches(props: RecentBatchesProps) {
  if (props.batches.length === 0) {
    return null;
  }
  return (
    <section>
      <h2 className="mb-2 text-sm font-semibold uppercase tracking-wide text-stone-500">Aiemmat lisäykset</h2>
      <ul className="divide-y divide-stone-200 overflow-hidden rounded-xl border border-stone-200 bg-white dark:divide-stone-800 dark:border-stone-800 dark:bg-stone-900">
        {props.batches.map((batch) => (
          <li key={batch.id}>
            <Link
              to={`/lisaa/${batch.id}`}
              className="flex flex-wrap items-baseline justify-between gap-2 px-5 py-3 hover:bg-stone-50 dark:hover:bg-stone-800/50"
            >
              <span className="font-medium">{formatDateTime(batch.created_at)}</span>
              <span className="text-sm text-stone-500">
                {fileCount(batch.file_count)} ·{" "}
                {batch.confirmed_at ? `tallennettu ${formatDateTime(batch.confirmed_at)}` : "esikatselussa"}
              </span>
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}
