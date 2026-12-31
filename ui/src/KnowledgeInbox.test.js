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
    expect(translate(language, "knowledge.inScope", { scope: "Atlas" })).toBe(language === "en" ? "Scope: Atlas" : "Bereik: Atlas");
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

  it("discards the old scope and ignores its pending reload when titles and slugs match", async () => {
    const projectPage = {slug: "notes", title: "Notes", body_md: "Project notes"};
    const globalPage = {slug: "notes", title: "Notes", body_md: "Global notes"};
    let finishProjectLoad;
    const projectLoad = new Promise((resolve) => { finishProjectLoad = resolve; });
    const onroute = vi.fn();
    const ctx = {scope: "project", scopeKey: "atlas", selected: projectPage.slug, creating: false,
      mode: "pages", seq: 0, loading: false, error: "", pages: [projectPage], proposals: [],
      filter: "notes", mobileReading: true, fullDiff: true, change: (action) => action(), onroute,
      api: {wikiList: (key) => key ? projectLoad : Promise.resolve([globalPage]), wikiProposals: async () => []}};
    runInNewContext(section(knowledge, '  async function load()', '\n  $effect(() => { void scopeKey;'), ctx);
    runInNewContext(section(knowledge, '  function switchScope(', '\n  function changeExcerpts('), ctx);

    const oldRequest = ctx.load();
    ctx.switchScope("global");
    expect(ctx.pages).toHaveLength(0);
    expect(ctx.selected).toBeNull();
    expect(ctx.mobileReading).toBe(false);
    expect(onroute).toHaveBeenCalledWith({scope: "global", page: null});

    ctx.scopeKey = null;
    await ctx.load();
    finishProjectLoad([projectPage]);
    await oldRequest;
    expect(ctx.pages).toEqual([globalPage]);
    expect(ctx.selected).toBe(globalPage.slug);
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
