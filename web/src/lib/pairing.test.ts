import { describe, expect, it } from "vitest";
import { pairCodeFromHash } from "./pairing";

describe("pairCodeFromHash", () => {
  it("reads a start-up token whole, including - and _", () => {
    // secrets.token_urlsafe() uses both characters; a token cut at "_" is rejected by the server.
    expect(pairCodeFromHash("#pair=Y5bYZG2f6vhR34Pos8WTrRQv_o8qM-EU")).toBe("Y5bYZG2f6vhR34Pos8WTrRQv_o8qM-EU");
    expect(pairCodeFromHash("#pair=__--abcd")).toBe("__--abcd");
  });

  it("reads a phone code, with or without its dash", () => {
    expect(pairCodeFromHash("#pair=BEEUKMWH")).toBe("BEEUKMWH");
    expect(pairCodeFromHash("#pair=BEEU-KMWH")).toBe("BEEU-KMWH");
  });

  it("finds the code among other hash parameters and stops at the next one", () => {
    expect(pairCodeFromHash("#view=notes&pair=abcd_1234&x=1")).toBe("abcd_1234");
  });

  it("returns null when there is no code", () => {
    expect(pairCodeFromHash("")).toBeNull();
    expect(pairCodeFromHash("#notes")).toBeNull();
    expect(pairCodeFromHash("#pair=ab")).toBeNull();
    expect(pairCodeFromHash("#repair=abcdefgh")).toBeNull();
  });
});
