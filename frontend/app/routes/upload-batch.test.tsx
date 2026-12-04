import type { ComponentProps } from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createRoutesStub } from "react-router";
import { afterEach, describe, expect, it } from "vitest";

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
    },
  ],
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
