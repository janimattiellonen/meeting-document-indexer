import type { ComponentProps } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createRoutesStub } from "react-router";
import { describe, expect, it } from "vitest";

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
      fields: { kind: "", meeting_date: "", number: "", organizing: false },
      problems: [],
      warnings: [],
    },
  ],
} as unknown as Batch;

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
