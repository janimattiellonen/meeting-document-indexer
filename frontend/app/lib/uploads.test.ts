import { describe, expect, it } from "vitest";

import type { BatchFile, UploadWarning } from "~/api/client";

import {
  changeErrorMessage,
  chosenFiles,
  confirmErrorMessage,
  fieldHint,
  fileCount,
  fileStatus,
  isBatchId,
  pageCount,
  parseFileChanges,
  saveBlocker,
  statusSummary,
  uploadErrorMessage,
  warningMessage,
} from "./uploads";

const READ = { kind: "board", meeting_date: "2031-04-02", number: "4/2031", organizing: false } as const;

function batchFile(overrides: Partial<BatchFile> = {}): BatchFile {
  return {
    id: 1,
    original_name: "poytakirja.pdf",
    page_count: 3,
    fields: READ,
    detected: READ,
    number_suggested: false,
    title: "Hallituksen kokous 4/2031",
    rel_path: "2031/4-2031/4_2031 Pöytäkirja.pdf",
    problems: [],
    warnings: [],
    ready: true,
    ...overrides,
  };
}

function warning(overrides: Partial<UploadWarning>): UploadWarning {
  return { code: "same_file", skips: true, ...overrides };
}

function formData(entries: Record<string, string>): FormData {
  const data = new FormData();
  for (const [name, value] of Object.entries(entries)) {
    data.append(name, value);
  }
  return data;
}

describe("fileStatus", () => {
  it("is ready when the file can be saved", () => {
    expect(fileStatus(batchFile(), false)).toBe("ready");
  });

  it("needs fixing when a field is missing", () => {
    expect(fileStatus(batchFile({ problems: ["date_missing"], ready: false }), false)).toBe("fix");
  });

  it("is skipped when a warning leaves the file out, even with a missing field", () => {
    const skipped = batchFile({ problems: ["date_missing"], warnings: [warning({})], ready: false });
    expect(fileStatus(skipped, false)).toBe("skipped");
  });

  it("stays ready when the warning doesn't leave the file out", () => {
    const elsewhere = warning({ code: "in_other_batch", skips: false, batch_id: "b" });
    expect(fileStatus(batchFile({ warnings: [elsewhere] }), false)).toBe("ready");
  });

  it("tells a saved file from one left out once the batch is saved", () => {
    expect(fileStatus(batchFile(), true)).toBe("saved");
    expect(fileStatus(batchFile({ warnings: [warning({})], ready: false }), true)).toBe("not_saved");
  });
});

describe("statusSummary", () => {
  it("counts the files in each status and leaves out the empty ones", () => {
    const files = [
      batchFile(),
      batchFile({ id: 2 }),
      batchFile({ id: 3, problems: ["kind_missing"], ready: false }),
    ];
    expect(statusSummary(files, false)).toBe("valmiina 2 · korjattavaa 1");
    expect(statusSummary(files, true)).toBe("tallennettu 2 · ohitettu 1");
    expect(statusSummary([], false)).toBe("");
  });
});

describe("saveBlocker", () => {
  it("allows saving when no file needs fixing and one is ready", () => {
    expect(
      saveBlocker([batchFile(), batchFile({ id: 2, warnings: [warning({})], ready: false })]),
    ).toBeNull();
  });

  it("explains why the batch can't be saved yet", () => {
    expect(saveBlocker([batchFile(), batchFile({ id: 2, problems: ["kind_missing"], ready: false })])).toBe(
      "Korjaa tai poista korjattavat tiedostot ennen tallentamista.",
    );
    expect(saveBlocker([batchFile({ warnings: [warning({})], ready: false })])).toBe(
      "Lisäyksessä ei ole tallennettavia tiedostoja.",
    );
  });
});

describe("fileCount", () => {
  it("uses the singular for one file", () => {
    expect(fileCount(1)).toBe("1 tiedosto");
    expect(fileCount(0)).toBe("0 tiedostoa");
    expect(fileCount(3)).toBe("3 tiedostoa");
  });
});

describe("pageCount", () => {
  it("uses the singular for one page", () => {
    expect(pageCount(1)).toBe("1 sivu");
    expect(pageCount(15)).toBe("15 sivua");
  });
});

describe("warningMessage", () => {
  it("tells an indexed meeting from one waiting to be indexed", () => {
    expect(warningMessage(warning({ code: "same_meeting", meeting_id: 7 }))).toBe(
      "Sama kokous on jo indeksoitu.",
    );
    expect(warningMessage(warning({ code: "same_meeting", meeting_id: null }))).toBe(
      "Sama kokous on jo lisätty, ja se odottaa indeksointia.",
    );
  });
});

describe("fieldHint", () => {
  it("marks a field that still has the value read from the file", () => {
    expect(fieldHint(batchFile(), "meeting_date")).toBe("tunnistettu");
  });

  it("marks nothing once the value is changed or empty", () => {
    const changed = batchFile({ fields: { ...READ, meeting_date: "2031-04-03" } });
    expect(fieldHint(changed, "meeting_date")).toBeNull();
    expect(fieldHint(batchFile(), "organizing")).toBeNull();
  });

  it("marks a proposed number as a suggestion", () => {
    const suggested = batchFile({ detected: { ...READ, number: null }, number_suggested: true });
    expect(fieldHint(suggested, "number")).toBe("ehdotus");
  });
});

describe("isBatchId", () => {
  it("accepts only a UUID", () => {
    expect(isBatchId("0b6f2a4e-1c3d-4e5f-8a9b-0c1d2e3f4a5b")).toBe(true);
    expect(isBatchId("0b6f2a4e")).toBe(false);
    expect(isBatchId("../kokoukset")).toBe(false);
  });
});

describe("parseFileChanges", () => {
  it("sends only the fields the form sent", () => {
    expect(parseFileChanges(formData({ meeting_date: "2031-04-03" }))).toEqual({
      meeting_date: "2031-04-03",
    });
    expect(parseFileChanges(formData({ organizing: "true" }))).toEqual({ organizing: true });
  });

  it("clears an emptied field", () => {
    expect(parseFileChanges(formData({ number: "  " }))).toEqual({ number: null });
    expect(parseFileChanges(formData({ meeting_date: "" }))).toEqual({ meeting_date: null });
    expect(parseFileChanges(formData({ kind: "" }))).toEqual({ kind: null });
  });

  it("trims a typed number", () => {
    expect(parseFileChanges(formData({ number: " 5/2031 " }))).toEqual({ number: "5/2031" });
  });

  it("accepts only the kinds the API knows", () => {
    expect(parseFileChanges(formData({ kind: "spring_general" }))).toEqual({ kind: "spring_general" });
    expect(parseFileChanges(formData({ kind: "toString" }))).toEqual({ kind: null });
  });
});

describe("chosenFiles", () => {
  it("leaves out the empty file a browser sends when none is chosen", () => {
    const data = new FormData();
    data.append("files", new File([], ""));
    data.append("files", new File(["%PDF-1.7"], "a.pdf"));
    expect(chosenFiles(data).map((file) => file.name)).toEqual(["a.pdf"]);
  });
});

describe("uploadErrorMessage", () => {
  it("names the file the API refused", () => {
    expect(uploadErrorMessage(400, { detail: { reason: "not_pdf", file: "muistio.docx" } })).toBe(
      "muistio.docx ei ole PDF-tiedosto. Yhtään tiedostoa ei otettu vastaan.",
    );
    expect(uploadErrorMessage(413, { detail: { reason: "too_large", file: "iso.pdf" } })).toBe(
      "iso.pdf on yli 50 Mt. Yhtään tiedostoa ei otettu vastaan.",
    );
  });

  it("falls back to the status for anything else", () => {
    expect(uploadErrorMessage(500, undefined)).toBe("Tiedostojen lähetys ei onnistunut (virhe 500).");
  });
});

describe("confirmErrorMessage", () => {
  it("explains a file that needs fixing", () => {
    expect(confirmErrorMessage(422)).toBe(
      "Kaikkia tiedostoja ei voi vielä tallentaa. Korjaa tai poista korjattavat tiedostot.",
    );
    expect(confirmErrorMessage(500)).toBe("Tallennus ei onnistunut (virhe 500).");
  });

  it("tells a confirmed batch from a file whose staged copy is missing", () => {
    expect(confirmErrorMessage(409, { detail: "the batch has been confirmed" })).toBe(
      "Lisäys on jo tallennettu.",
    );
    expect(confirmErrorMessage(409, { detail: { reason: "staged_file_missing", file_ids: [2] } })).toBe(
      "Joidenkin tiedostojen esikatselukopio puuttuu. Poista ne ja tallenna uudelleen.",
    );
  });
});

describe("changeErrorMessage", () => {
  it("explains a confirmed batch", () => {
    expect(changeErrorMessage(409)).toBe("Lisäys on jo tallennettu, joten sitä ei voi enää muuttaa.");
  });
});
