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
    expect(inbox).toContain('<WikiReview project={scope.project} {liveTick} onchanged={onseen} />');
    expect(inbox).toContain('value: "knowledge", label:');
    expect(inbox).toContain('let unreadTotal = $derived(unreadGroups + alerts.length)');
    const snippet = section(inbox, '      {#each knowledgeScopes as scope', '    {:else if panel === "notifications"}')
      .replaceAll('$t(', 'tr(')
      .replace('<WikiReview project={scope.project} {liveTick} onchanged={onseen} />', '<p>{scope.count}</p>')
      .replace('<EmptyState icon={Bell} title={tr("wiki.noProposals")} />', '{tr("wiki.noProposals")}');
    const template = `<script>let { knowledgeScopes, tr } = $props();</script>${snippet}`;
    const js = compile(template, { generate: "server" }).js.code.replace(
      "'svelte/internal/server'", JSON.stringify(pathToFileURL(createRequire(import.meta.url).resolve("svelte/internal/server")).href),
    );
    const component = (await import(`data:text/javascript,${encodeURIComponent(js)}`)).default;
    const scopes = [{ project: null, count: 1 }, { project: "TEST", count: 1 }];
    const html = render(component, { props: { knowledgeScopes: scopes, tr: (key, vars) => translate(language, key, vars) } }).body;
    expect(html).toContain(language === "en" ? "Global" : "Globaal");
    expect(html).toContain("TEST");
    expect(translate(language, "wiki.review")).toBe(language === "en" ? "Knowledge proposals" : "Kennisvoorstellen");
    expect(translate(language, "wiki.proposedContent")).toBe(language === "en" ? "Proposed content" : "Voorgestelde inhoud");
    expect(review).toContain('renderMarkdown(proposal.body_md)');
    expect(review).toContain('lineDiff(proposal.current_body, proposal.body_md)');
    const proposalMarkup = section(review, '  <aside aria-label=', '\n{/if}')
      .replaceAll('$tr(', 'tr(')
      .replace('<DiffView segments={lineDiff(proposal.current_body, proposal.body_md)} variant="bordered" ariaLabel={tr("wiki.reviewChange")} />', '<div>DIFF</div>');
    const proposalTemplate = `<script>let { proposals, tr, renderMarkdown } = $props(); let readOnly = false, busy = false; function review() {}</script>${proposalMarkup}`;
    const proposalJs = compile(proposalTemplate, { generate: "server" }).js.code.replace(
      "'svelte/internal/server'", JSON.stringify(pathToFileURL(createRequire(import.meta.url).resolve("svelte/internal/server")).href),
    );
    const proposalComponent = (await import(`data:text/javascript,${encodeURIComponent(proposalJs)}`)).default;
    const proposalHtml = render(proposalComponent, { props: {
      proposals: [{ id: 1, title: "Example", author: "agent", slug: "example", body_md: "Readable content", current_body: "" },
        { id: 2, title: "Existing", author: "agent", slug: "existing", body_md: "Changed", current_body: "Before" }],
      tr: (key, vars) => translate(language, key, vars), renderMarkdown: (value) => `<p>${value}</p>`,
    } }).body;
    expect(proposalHtml).toContain("Example");
    expect(proposalHtml).toContain("@agent");
    expect(proposalHtml).toContain("Readable content");
    expect(proposalHtml).toContain("DIFF");
    expect(proposalHtml).toContain(language === "en" ? "Approve" : "Goedkeuren");
    expect(proposalHtml).toContain(language === "en" ? "Reject" : "Afwijzen");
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
  });
});
