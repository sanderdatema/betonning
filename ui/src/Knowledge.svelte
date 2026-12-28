<script>
  import { onDestroy } from "svelte";
  import { t } from "./lib/i18n.js";
  import { api } from "./api.js";
  import { renderMarkdown } from "./lib/markdown.js";
  import { lineDiff } from "./lib/diff.js";
  import MarkdownEditor from "./MarkdownEditor.svelte";
  import DiffView from "./DiffView.svelte";
  import ConfirmBar from "./ConfirmBar.svelte";
  import SegmentedControl from "./SegmentedControl.svelte";

  let { project = null, projectName = "", projectArchived = false, initialScope = "project", initialProposals = false, liveTick = 0, onchanged = () => {}, onleaveguard = () => {} } = $props();
  let scope = $state(initialScope === "global" || !project ? "global" : "project");
  let mode = $state(initialProposals ? "proposals" : "pages");
  let pages = $state([]), proposals = $state([]), selected = $state(null);
  let editing = $state(false), creating = $state(false), title = $state(""), body = $state(""), base = $state(null);
  let error = $state(""), notice = $state(""), loading = $state(true), busy = $state(false), pendingLeave = $state(null);
  let scopeKey = $derived(scope === "global" ? null : project);
  let readOnly = $derived(scope === "project" && projectArchived);
  let current = $derived(pages.find((page) => page.slug === selected));
  let proposal = $derived(proposals.find((item) => item.id === selected));
  let dirty = $derived((editing || creating) && (creating ? !!(title || body) : title !== base?.title || body !== base?.body_md));
  let seq = 0;
  function guard(action) { if (dirty || busy) { if (dirty && !busy) pendingLeave = action; return false; } action(); return true; }
  $effect(() => { onleaveguard(guard); });
  onDestroy(() => onleaveguard(null));
  function beforeUnload(event) { if (dirty) { event.preventDefault(); event.returnValue = ""; } }
  function change(action) { guard(() => { editing = false; creating = false; error = ""; notice = ""; action(); }); }
  async function load() {
    const request = ++seq, target = scopeKey;
    loading = true; error = "";
    const [pageResult, proposalResult] = await Promise.allSettled([api.wikiList(target), api.wikiProposals(target)]);
    if (request !== seq) return;
    pages = pageResult.status === "fulfilled" ? pageResult.value : [];
    proposals = proposalResult.status === "fulfilled" ? proposalResult.value : [];
    if (pageResult.status === "rejected" || proposalResult.status === "rejected") {
      error = [pageResult.status === "rejected" ? `${$t("knowledge.items")}: ${pageResult.reason.message}` : "", proposalResult.status === "rejected" ? `${$t("wiki.review")}: ${proposalResult.reason.message}` : ""].filter(Boolean).join(" · ");
    }
    loading = false;
  }
  $effect(() => { void scopeKey; void liveTick; load(); });
  function startEdit() { if (readOnly || !current) return; base = current; title = current.title; body = current.body_md; editing = true; notice = ""; }
  function startCreate() { if (readOnly) return; change(() => { selected = null; title = ""; body = ""; creating = true; }); }
  async function save() {
    if (busy || readOnly) return;
    if (!title.trim()) { error = $t("wiki.validation"); return; }
    busy = true; error = ""; notice = "";
    try {
      const result = creating
        ? await api.wikiCreate(scopeKey, {slug: title.trim(), title: title.trim(), body_md: body})
        : await api.wikiUpdate(scopeKey, selected, {title: title.trim(), body_md: body, expected_revision: base.revision});
      editing = false; creating = false;
      if (result.status === "pending") notice = $t("wiki.proposalSaved");
      else selected = result.slug || selected;
      await load(); onchanged();
    } catch (e) { error = e.status === 409 ? $t("wiki.editConflict") : e.message; }
    finally { busy = false; }
  }
  async function review(approve) {
    if (busy || readOnly || !proposal) return;
    busy = true; error = "";
    try { await api.wikiReview(proposal.id, approve); selected = null; await load(); onchanged(); }
    catch (e) { error = e.message; }
    finally { busy = false; }
  }
</script>
<svelte:window onbeforeunload={beforeUnload} />
<section class="knowledge" aria-label={$t("knowledge.title")}>
  <header><h1>{$t("knowledge.title")}</h1>
    {#if project}<SegmentedControl itemAria="pressed" variant="soft" ariaLabel={$t("wiki.scope")} value={scope} options={[{value:"global", label:$t("wiki.global")},{value:"project", label:projectName || project}]} onchange={(value) => change(() => { scope = value; selected = null; })} />{/if}
  </header>
  {#if pendingLeave}<ConfirmBar role="alertdialog" focus ariaLabel={$t("wiki.unsavedTitle")} message={$t("wiki.unsaved")} confirmLabel={$t("wiki.discard")} cancelLabel={$t("wiki.keepEditing")} onconfirm={() => { const action = pendingLeave; pendingLeave = null; editing = false; creating = false; action?.(); }} oncancel={() => pendingLeave = null} />{/if}
  {#if error}<p role="alert" class="error">{error}</p>{/if}
  {#if notice}<p role="status">{notice}</p>{/if}
  <div class="layout">
    <aside>
      <SegmentedControl itemAria="pressed" ariaLabel={$t("knowledge.sections")} value={mode} options={[{value:"pages",label:$t("knowledge.items")},{value:"proposals",label:`${$t("wiki.review")} · ${proposals.length}`}]} onchange={(value) => change(() => {mode = value; selected = null;})} />
      {#if loading}<p role="status">{$t("wiki.loading")}</p>
      {:else if mode === "pages"}
        <button class="primary new" disabled={readOnly} onclick={startCreate}>{$t("knowledge.new")}</button>
        <nav aria-label={$t("knowledge.items")}>
          {#each pages as page (page.slug)}<button class="row" class:active={selected === page.slug} aria-pressed={selected === page.slug} onclick={() => change(() => selected = page.slug)}>{page.title}</button>{:else}<p>{$t("knowledge.empty")}</p>{/each}
        </nav>
      {:else}
        <nav aria-label={$t("wiki.review")}>
          {#each proposals as item (item.id)}<button class="row" class:active={selected === item.id} aria-pressed={selected === item.id} onclick={() => change(() => selected = item.id)}><strong>{item.title}</strong><small>{$t("wiki.by")} @{item.author}</small></button>{:else}<p>{$t("wiki.noProposals")}</p>{/each}
        </nav>
      {/if}
    </aside>
    <main>
      {#if editing || creating}
        <h2>{$t(creating ? "knowledge.new" : "wiki.edit")}</h2>
        <label>{$t("wiki.title")}<input class="full" bind:value={title} disabled={busy || readOnly} /></label>
        <div class="field-label">{$t("wiki.content")}</div>
        <MarkdownEditor value={body} rows={14} ariaLabel={$t("wiki.content")} oninput={(event) => body = event.currentTarget.value} />
        <div class="actions"><button class="primary" disabled={busy || readOnly} onclick={save}>{$t("common.save")}</button><button disabled={busy} onclick={() => change(() => {})}>{$t("common.cancel")}</button></div>
      {:else if mode === "pages" && current}
        <div class="heading"><h2>{current.title}</h2><button disabled={readOnly} onclick={startEdit}>{$t("wiki.edit")}</button></div>
        <div class="md body">{@html renderMarkdown(current.body_md)}</div>
      {:else if mode === "proposals" && proposal}
        <h2>{proposal.title}</h2><p class="muted">{$t("wiki.by")} @{proposal.author} · {proposal.slug}</p>
        <p>{$t("wiki.reviewNote", {slug:proposal.slug})}</p>
        {#if proposal.current_body}<h3>{$t("wiki.reviewChange")}</h3><DiffView segments={lineDiff(proposal.current_body, proposal.body_md)} variant="bordered" ariaLabel={$t("wiki.reviewChange")} />{:else}<h3>{$t("wiki.proposedContent")}</h3><div class="md body">{@html renderMarkdown(proposal.body_md)}</div>{/if}
        <div class="actions"><button class="primary" disabled={busy || readOnly} onclick={() => review(true)}>{$t("wiki.approve")}</button><button disabled={busy || readOnly} onclick={() => review(false)}>{$t("wiki.reject")}</button></div>
      {:else}<p class="muted">{$t(mode === "pages" ? "knowledge.selectItem" : "knowledge.selectProposal")}</p>{/if}
    </main>
  </div>
</section>
<style>
  .knowledge { max-width: 1280px; margin: auto; padding: var(--space-5); }
  header, .heading { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:var(--space-3); }
  h1 { margin:0 0 var(--space-4); } h2 { margin-top:0; font-size:var(--text-xl); font-weight:600; } h3 { font-size:var(--text-sm); }
  .layout { display:grid; grid-template-columns:minmax(210px, 280px) minmax(0, 1fr); gap:var(--space-5); }
  aside { border-right:1px solid var(--border); padding-right:var(--space-4); min-width:0; }
  nav { display:flex; flex-direction:column; gap:var(--space-1); margin-top:var(--space-3); }
  .row { text-align:left; display:flex; align-items:flex-start; flex-direction:column; gap:var(--space-1); white-space:normal; overflow-wrap:anywhere; }
  .row.active { border-color:var(--accent); background:var(--surface-2); } small, .muted { color:var(--text-secondary); }
  .new { margin-top:var(--space-3); } main { min-width:0; } label, .field-label { display:block; margin:var(--space-3) 0 var(--space-2); } label input { display:block; margin-top:var(--space-2); }
  .body { overflow-wrap:anywhere; line-height:1.6; } .actions { display:flex; gap:var(--space-2); margin-top:var(--space-4); } .error { color:var(--danger); }
  @media (max-width:700px) { .layout { grid-template-columns:1fr; } aside { border-right:0; border-bottom:1px solid var(--border); padding:0 0 var(--space-4); } }
</style>
