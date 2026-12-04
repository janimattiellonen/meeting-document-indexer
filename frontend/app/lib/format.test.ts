import { describe, expect, it } from "vitest";

import {
  attendanceStatusLabel,
  formatDate,
  formatDateTime,
  formatTime,
  meetingTypeLabel,
  yearOf,
} from "./format";

describe("format", () => {
  it("formats dates the Finnish way without a time zone shift", () => {
    expect(formatDate("2026-05-12")).toBe("12.5.2026");
    expect(formatDate("2025-12-08")).toBe("8.12.2025");
    expect(formatDate(null)).toBe("päivämäärä puuttuu");
  });

  it("formats times with a dot", () => {
    expect(formatTime("18:05:00")).toBe("18.05");
    expect(formatTime(null)).toBeNull();
  });

  it("formats a moment in local time, the Finnish way", () => {
    // No offset: the string is read as local time, so the test doesn't depend on the time zone.
    expect(formatDateTime("2031-12-04T09:05:00")).toBe("4.12.2031 klo 9.05");
    expect(formatDateTime("2031-03-15T18:30:00")).toBe("15.3.2031 klo 18.30");
  });

  it("names meeting types in Finnish", () => {
    expect(meetingTypeLabel("board")).toBe("Hallituksen kokous");
    expect(meetingTypeLabel("autumn_general")).toBe("Syyskokous");
  });

  it("names attendance statuses in Finnish, and shows an unknown one as it is", () => {
    expect(attendanceStatusLabel("present")).toBe("läsnä");
    expect(attendanceStatusLabel("absent")).toBe("poissa");
    expect(attendanceStatusLabel("toString")).toBe("toString");
  });

  it("takes the year of a date", () => {
    expect(yearOf("2019-04-02")).toBe("2019");
    expect(yearOf(null)).toBe("Ei päivämäärää");
  });
});
