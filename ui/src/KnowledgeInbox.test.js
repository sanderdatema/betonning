import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { pathToFileURL } from "node:url";
import { runInNewContext } from "node:vm";
import { compile } from "svelte/compiler";
import { render } from "svelte/server";
import { describe, expect, it, vi } from "vitest";
import { translate } from "./lib/i18n.js";

const app = readFileSync(new URL("./App.svelte", import.meta.url), "utf8");
const inbox = readFileSync(new URL("./Inbox.svelte", import.meta.url), "utf8");
const review = readFileSync(new URL("./WikiReview.svelte", import.meta.url), "utf8");
const section = (text, start, end) => text.slice(text.indexOf(start), text.indexOf(end, text.indexOf(start)));

describe("knowledge review from the inbox", () => {
  it.each(["en", "nl"])("shows both scopes and reviews a proposal in %s", async (language) => {
    expect(app).toContain('{#if knowledgeScopes.length}<span class="inbox-knowledge-badge"');
    expect(app).toContain('{knowledgeScopes}');
    expect(inbox).toContain('<WikiReview project={knowledgeProject} {liveTick} onchanged={onseen} />');
    expect(inbox).toContain('let unreadTotal = $derived(unreadGroups + alerts.length)');
    const snippet = section(inbox, '    {#if knowledgeScopes.length}', '    {#if alerts.length}')
      .replaceAll('$t(', 'tr(');
    const template = `<script>let { knowledgeScopes, tr } = $props(); let knowledgeProject = null, panel = "notifications";</script>${snippet}`;
    const js = compile(template, { generate: "server" }).js.code.replace(
      "'svelte/internal/server'", JSON.stringify(pathToFileURL(createRequire(import.meta.url).resolve("svelte/internal/server")).href),
    );
    const component = (await import(`data:text/javascript,${encodeURIComponent(js)}`)).default;
    const scopes = [{ project: null, count: 1 }, { project: "TEST", count: 1 }];
    const html = render(component, { props: { knowledgeScopes: scopes, tr: (key, vars) => translate(language, key, vars) } }).body;
    expect(html).toContain(language === "en" ? "knowledge proposal awaiting review" : "kennisvoorstel wacht op beoordeling");
    expect(html).toContain(language === "en" ? "Global" : "Globaal");
    expect(html).toContain("TEST");
    expect(inbox).toContain('knowledgeProject = scope.project; panel = "knowledge"');
    const pending = [{ id: 1, title: "Example", body_md: "Proposed", current_body: "" }];
    const ctx = { project: null, readOnly: false, seq: 0, proposals: [], error: "", busy: false,
      onchanged: vi.fn(), api: { wikiProposals: vi.fn(async () => [...pending]), wikiReview: vi.fn(async () => { pending.pop(); }) } };
    const load = section(review, '  async function load()', '  $effect(');
    const action = section(review, '  async function review(', '\n</script>');
    runInNewContext(`${load}\n${action}`, ctx);
    await ctx.load();
    expect(ctx.proposals).toHaveLength(1);
    await ctx.review(1, true);
    expect(ctx.api.wikiReview).toHaveBeenCalledWith(1, true);
    expect(ctx.proposals).toHaveLength(0);
    expect(ctx.onchanged).toHaveBeenCalledOnce();
    expect(inbox).toContain('onclick={() => (panel = "notifications")}');
  });
});
