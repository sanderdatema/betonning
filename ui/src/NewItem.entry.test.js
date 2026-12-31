import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import { describe, expect, it, vi } from "vitest";
import { get } from "svelte/store";
import { setLocale, t } from "./lib/i18n.js";

const app = readFileSync(new URL("./App.svelte", import.meta.url), "utf8");
const form = readFileSync(new URL("./NewItem.svelte", import.meta.url), "utf8");
const section = (text, start, end) => text.slice(text.indexOf(start), text.indexOf(end, text.indexOf(start)));

function entry(initial) {
  const context = {
    initial, $state: (v) => v, untrack: (fn) => fn(), draft: {}, clearDraft: vi.fn(), projectKey: "TEST", title: "Example", description: "Rule text", stateName: "", workload: "",
    assignee: "", humanTestRequired: false, dueDate: "", deferUntil: "", selectedLabels: [],
    milestone: "", parentRef: "", pendingImages: [], pendingRelations: [], reviewBy: "", scopeKind: "project",
    createdPending: null, busy: false, error: "", me: { kind: "human" },
    stripPlaceholders: (text) => text, oncreated: vi.fn(), onerror: vi.fn(),
    api: { createItem: vi.fn(async () => ({ ref: "TEST-1" })), createGuardrail: vi.fn(async () => ({ ref: "TEST-2" })) },
  };
  const kind = section(form, "  const isGuardrail =", "  let scopeKind");
  const submit = section(form, "  async function submit(e)", "  const descPicker");
  runInNewContext(`${kind}\n${submit}`, context);
  return context;
}

describe("new ticket and guardrail entry points", () => {
  it("routes the ordinary form to task creation and preserves legacy rule origins", async () => {
    expect(form).not.toContain('value: "guardrail"');
    const task = entry({});
    await task.submit({ preventDefault() {} });
    expect(task.api.createItem).toHaveBeenCalledOnce();
    expect(task.api.createGuardrail).not.toHaveBeenCalled();
    expect(task.clearDraft).toHaveBeenCalledOnce();
    const plan = entry({ itemType: "plan" });
    await plan.submit({ preventDefault() {} });
    expect(plan.api.createItem).toHaveBeenCalledWith("TEST", expect.objectContaining({ item_type: "plan" }));
    for (const initial of [{ guardrail: true }, { originRef: "TEST-9" }]) {
      const rule = entry(initial);
      await rule.submit({ preventDefault() {} });
      expect(rule.api.createGuardrail).toHaveBeenCalledWith("TEST", expect.objectContaining({ origin_ref: initial.originRef || null }));
      expect(rule.api.createItem).not.toHaveBeenCalled();
    }
  });
  it("places a human-only rule action in rule management and retains the task action", () => {
    const toolbar = section(app, '  {#if showRules && current}', '      {#if rulesError}');
    expect(toolbar).toContain('{#if me?.kind === "human"}');
    expect(toolbar).toContain('disabled={projectReadOnly}');
    expect(toolbar).toContain('openNew("", { guardrail: true })');
    expect(app).toContain('onclick={() => openNew()} aria-label={$t("nav.newTicket")}');
    expect(app).toContain('onnew={onNewSubtask}');
    for (const language of ["en", "nl"]) {
      setLocale(language);
      const translate = get(t);
      expect(translate("rules.new")).toBe(language === "en" ? "New guardrail" : "Nieuwe guardrail");
      expect(translate("nav.newTicket")).toBe(language === "en" ? "New ticket" : "Nieuwe ticket");
    }
    setLocale("en");
  });
});
