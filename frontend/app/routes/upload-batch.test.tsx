import type { ComponentProps } from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createRoutesStub } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Batch } from "~/api/client";

import UploadBatch from "./upload-batch";

const batch = {
  id: "abc",
  created_at: "2026-01-01T00:00:00Z",
  confirmed_at: null,
  files: [
    {
      id: 1,
      original_name: "a.pdf",
      title: null,
      rel_path: null,
      page_count: 2,
      fields: { kind: "board", meeting_date: "", number: "", organizing: false },
      detected: {},
      number_suggested: false,
      problems: [],
      warnings: [],
      indexing: null,
    },
  ],
  indexing: null,
} as unknown as Batch;

afterEach(cleanup);

const routeProps = { loaderData: { batch }, actionData: undefined } as unknown as ComponentProps<
  typeof UploadBatch
>;

describe("editing two fields of one file in quick succession", () => {
  it("does not interrupt the first save when the second starts", async () => {
    const signals: AbortSignal[] = [];
    const Stub = createRoutesStub([
      {
        path: "/lisaa/:batchId",
        Component: () => <UploadBatch {...routeProps} />,
        loader: () => null,
        HydrateFallback: () => null,
        action: async ({ request }) => {
          signals.push(request.signal);
          await new Promise((resolve) => setTimeout(resolve, 50));
          return null;
        },
      },
    ]);
    render(<Stub initialEntries={["/lisaa/abc"]} />);

    await screen.findByRole("combobox");
    const date = document.querySelector<HTMLInputElement>('input[type="date"]')!;
    fireEvent.change(date, { target: { value: "2026-03-04" } });
    fireEvent.blur(date);
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "board" } });

    await waitFor(() => expect(signals).toHaveLength(2));
    expect(signals[0]?.aborted).toBe(false);
  });
});

describe("a failed save", () => {
  it("stops being shown once a later save of another field succeeds", async () => {
    const Stub = createRoutesStub([
      {
        path: "/lisaa/:batchId",
        Component: () => <UploadBatch {...routeProps} />,
        loader: () => null,
        HydrateFallback: () => null,
        action: async ({ request }) => {
          const form = await request.formData();
          return form.has("number") ? { error: "Palvelin ei hyväksynyt arvoa." } : null;
        },
      },
    ]);
    render(<Stub initialEntries={["/lisaa/abc"]} />);

    await screen.findByRole("combobox");
    const number = screen.getByPlaceholderText("esim. 4/2026");
    fireEvent.change(number, { target: { value: "x" } });
    fireEvent.blur(number);
    expect((await screen.findByRole("alert")).textContent).toBe("Palvelin ei hyväksynyt arvoa.");

    fireEvent.change(screen.getByRole("combobox"), { target: { value: "other" } });
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  });
});

function stubWith(
  page: Batch,
  action: (form: FormData) => unknown = () => null,
  loader: () => null = () => null,
) {
  const props = { loaderData: { batch: page }, actionData: undefined } as unknown as ComponentProps<
    typeof UploadBatch
  >;
  return createRoutesStub([
    {
      path: "/lisaa/:batchId",
      Component: () => <UploadBatch {...props} />,
      loader,
      HydrateFallback: () => null,
      action: async ({ request }) => action(await request.formData()),
    },
  ]);
}

const readyFile = {
  ...batch.files[0],
  fields: { kind: "spring_general", meeting_date: "2026-04-25", number: null, organizing: false },
  title: "Yhdistyksen kevätkokous 2026",
  rel_path: "2026/Kevätkokous 2026/Kevätkokouksen 2026 pöytäkirja.pdf",
  ready: true,
};

describe("saving the batch", () => {
  it("is not possible while a file needs fixing", async () => {
    const Stub = stubWith(batch);
    render(<Stub initialEntries={["/lisaa/abc"]} />);

    const save = await screen.findByRole("button", { name: "Tallenna ja indeksoi" });
    expect(save).toHaveProperty("disabled", true);
    expect(screen.getByText("Korjaa tai poista korjattavat tiedostot ennen tallentamista.")).toBeTruthy();
  });

  it("posts the confirmation when every file is ready", async () => {
    const intents: unknown[] = [];
    const Stub = stubWith({ ...batch, files: [readyFile] } as Batch, (form) => {
      intents.push(form.get("intent"));
      return null;
    });
    render(<Stub initialEntries={["/lisaa/abc"]} />);

    fireEvent.click(await screen.findByRole("button", { name: "Tallenna ja indeksoi" }));

    await waitFor(() => expect(intents).toEqual(["confirm"]));
  });

  it("shows what became of each file once done", async () => {
    const skipped = {
      ...readyFile,
      id: 2,
      original_name: "b.pdf",
      rel_path: null,
      ready: false,
      warnings: [{ code: "same_file", skips: true, meeting_id: null, file_id: null, batch_id: null }],
    };
    const indexed = {
      ...readyFile,
      indexing: { status: "indexed", meeting_id: 7, error: null, seconds: 92 },
    };
    const saved = {
      ...batch,
      confirmed_at: "2026-01-02T00:00:00Z",
      files: [skipped, indexed],
      indexing: { state: "done", reason: null },
    } as Batch;
    const Stub = stubWith(saved);
    render(<Stub initialEntries={["/lisaa/abc"]} />);

    expect(await screen.findByText("Ohitettu", { selector: "span.rounded-full" })).toBeTruthy();
    expect(screen.getByText("Indeksoitu", { selector: "span.rounded-full" })).toBeTruthy();
    expect(screen.getByRole("status").textContent).toBe("Kaikki tallennetut tiedostot on indeksoitu.");
    expect(screen.getByRole("link", { name: "Avaa kokous" }).getAttribute("href")).toBe("/kokoukset/7");
    expect(screen.queryByRole("button", { name: "Tallenna ja indeksoi" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Jatka indeksointia" })).toBeNull();
    // The skipped file is selected first; its uploaded copy is gone.
    expect(
      screen.getByText("Ohitettua tiedostoa ei tallennettu, joten sitä ei voi enää näyttää."),
    ).toBeTruthy();
  });
});

describe("indexing in the background", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("shows the progress and reloads the batch every 5 s while running", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const running = {
      ...batch,
      confirmed_at: "2026-01-02T00:00:00Z",
      files: [
        { ...readyFile, indexing: { status: "indexing", meeting_id: null, error: null, seconds: 30 } },
        {
          ...readyFile,
          id: 2,
          indexing: { status: "waiting", meeting_id: null, error: null, seconds: null },
        },
      ],
      indexing: { state: "running", reason: null },
    } as Batch;
    let loads = 0;
    const Stub = stubWith(running, undefined, () => {
      loads += 1;
      return null;
    });
    render(<Stub initialEntries={["/lisaa/abc"]} />);

    expect((await screen.findByRole("status")).textContent).toBe(
      "Indeksoidaan: 0/2 valmiina, noin 3 min jäljellä.",
    );
    expect(screen.getByText("Indeksoidaan", { selector: "span.rounded-full" })).toBeTruthy();
    expect(screen.getByText("Indeksointi on kestänyt 30 s.")).toBeTruthy();
    const before = loads;
    await vi.advanceTimersByTimeAsync(5000);
    await waitFor(() => expect(loads).toBe(before + 1));
  });

  it("offers to continue an interrupted batch", async () => {
    const intents: unknown[] = [];
    const interrupted = {
      ...batch,
      confirmed_at: "2026-01-02T00:00:00Z",
      files: [
        { ...readyFile, indexing: { status: "pending", meeting_id: null, error: null, seconds: null } },
      ],
      indexing: { state: "interrupted", reason: null },
    } as Batch;
    const Stub = stubWith(interrupted, (form) => {
      intents.push(form.get("intent"));
      return null;
    });
    render(<Stub initialEntries={["/lisaa/abc"]} />);

    fireEvent.click(await screen.findByRole("button", { name: "Jatka indeksointia" }));

    await waitFor(() => expect(intents).toEqual(["index"]));
  });
});
