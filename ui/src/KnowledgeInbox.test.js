import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import { describe, expect, it, vi } from "vitest";
import { translate } from "./lib/i18n.js";

const app = readFileSync(new URL("./App.svelte", import.meta.url), "utf8");
const inbox = readFileSync(new URL("./Inbox.svelte", import.meta.url), "utf8");
const knowledge = readFileSync(new URL("./Knowledge.svelte", import.meta.url), "utf8");
const section = (text, start, end) => text.slice(text.indexOf(start), text.indexOf(end, text.indexOf(start)));

describe("knowledge navigation and review", () => {
  it.each(["en", "nl"])("keeps the inbox entry and knowledge labels available in %s", (language) => {
    expect(app).toContain('{#if knowledgeScopes.length}<span class="inbox-knowledge-badge"');
    expect(app).toContain('activeView === "knowledge"');
    expect(inbox).toContain('onknowledge(scope.project)');
    expect(translate(language, "knowledge.title")).toBe(language === "en" ? "Knowledge" : "Kennis");
    expect(translate(language, "wiki.review")).toBe(language === "en" ? "Knowledge proposals" : "Kennisvoorstellen");
    expect(app).toContain('confirmed !== true && activeView === "knowledge"');
  });

  it("keeps readable items when proposals are forbidden", async () => {
    const ctx = { selected: null, creating: false, mode: "pages", seq: 0, scopeKey: null, loading: false, error: "", pages: [], proposals: [],
      $t: (key) => key, api: { wikiList: vi.fn(async () => [{slug: "a", title: "A"}]), wikiProposals: vi.fn(async () => { throw Error("Forbidden"); }) } };
    runInNewContext(section(knowledge, '  async function load()', '\n  $effect(() => { void scopeKey;'), ctx);
    await ctx.load();
    expect(ctx.pages[0].title).toBe("A");
    expect(ctx.proposals).toHaveLength(0);
    expect(ctx.error).toContain("Forbidden");
    expect(ctx.loading).toBe(false);
  });

  it("saves the selected item with its expected revision", async () => {
    const update = vi.fn(async () => ({slug: "a"}));
    const ctx = { busy:false, readOnly:false, title:"Example", body:"Updated", error:"", notice:"", creating:false, editing:true, scopeKey:null, selected:"a", base:{revision:"r1"},
      $t: (key) => key, api:{wikiUpdate:update}, load:vi.fn(async () => {}), onroute:vi.fn(), scope:"global", onchanged:vi.fn() };
    runInNewContext(section(knowledge, '  async function save()', '\n  async function review('), ctx);
    await ctx.save();
    expect(update).toHaveBeenCalledWith(null, "a", {title:"Example", body_md:"Updated", expected_revision:"r1"});
    expect(ctx.editing).toBe(false);
    expect(ctx.onchanged).toHaveBeenCalledOnce();
  });
});
