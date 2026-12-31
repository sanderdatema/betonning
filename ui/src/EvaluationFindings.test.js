import { describe, it, expect, vi, afterEach } from "vitest";
import { api } from "./api.js";
import { uiMessages } from "./lib/uiMessages.js";

afterEach(() => vi.unstubAllGlobals());

describe("evaluation review API", () => {
  it("loads paginated history and submits the explicit decision", async () => {
    const fetch = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => ({ items: [], next_offset: null }) });
    vi.stubGlobal("fetch", fetch);
    await api.evaluations("EX-1", 100);
    await api.decideEvaluation("EX-1", 7, { decision: "linked", reason: "Already tracked", followup_ref: "EX-2" });
    expect(fetch.mock.calls[0][0]).toBe("/api/v1/items/EX-1/evaluations?limit=100&offset=100");
    expect(fetch.mock.calls[1][0]).toBe("/api/v1/items/EX-1/evaluations/7/decision");
    expect(JSON.parse(fetch.mock.calls[1][1].body)).toEqual({ decision: "linked", reason: "Already tracked", followup_ref: "EX-2" });
  });
  it("provides English and Dutch labels for the review flow, decisions, and categories", () => {
    const keys = [
      "open", "rejected", "linked", "converted", "bug", "suspicion", "improvement",
      "design_question", "preference", "performance", "limitation", "confirm", "loadError",
      "counts", "review", "feedback", "evidenceUnverified", "evidenceMissing", "evidenceNone",
      "confirmedTicket", "proposedTicket", "proposedDraft", "followupUnavailable",
      "keep", "reject", "accept", "link", "convert", "followupChoice", "preview", "confirmHeading",
      "effect.open", "effect.rejected", "effect.linked", "effect.converted",
    ];
    for (const language of ["en", "nl"]) for (const key of keys) expect(uiMessages[language][`evaluation.${key}`]).toBeTruthy();
  });
});
