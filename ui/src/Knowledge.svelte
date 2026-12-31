<script>
  import { onDestroy, tick } from "svelte";
  import { ArrowLeft, ChevronRight, FileText, GitPullRequest, Pencil, Plus, Search, Trash2 } from "@lucide/svelte";
  import { t } from "./lib/i18n.js";
  import { api } from "./api.js";
  import { renderKnowledgeMarkdown } from "./lib/markdown.js";
  import { lineDiff } from "./lib/diff.js";
  import MarkdownEditor from "./MarkdownEditor.svelte";
  import DiffView from "./DiffView.svelte";
  import ConfirmBar from "./ConfirmBar.svelte";
  import SegmentedControl from "./SegmentedControl.svelte";

  let { project = null, projectName = "", projectArchived = false, initialScope = "project", initialPage = null, initialProposals = false, liveTick = 0, onroute = () => {}, onchanged = () => {}, onleaveguard = () => {} } = $props();
  let scope = $state(initialScope === "global" || !project ? "global" : "project");
  let mode = $state(initialProposals ? "proposals" : "pages");
  let pages = $state([]), proposals = $state([]), selected = $state(initialProposals ? null : initialPage);
  let editing = $state(false), creating = $state(false), title = $state(""), body = $state(""), base = $state(null);
  let error = $state(""), notice = $state(""), loading = $state(true), busy = $state(false), pendingLeave = $state(null);
  let filter = $state(""), mobileReading = $state(!!initialPage), filterField = $state(), readerHeading = $state();
  let confirmingDelete = $state(false), deleteButton = $state();
  let fullDiff = $state(false);
  let scopeKey = $derived(scope === "global" ? null : project);
  let readOnly = $derived(scope === "project" && projectArchived);
  let current = $derived(pages.find((page) => page.slug === selected));
  let pageTitles = $derived(new Map(pages.map((page) => [page.slug, page.title])));
  let proposal = $derived(proposals.find((item) => item.id === selected));
  let diff = $derived(proposal?.current_body == null ? [] : lineDiff(proposal.current_body, proposal.body_md));
  let excerpts = $derived(changeExcerpts(diff));
  let entries = $derived((mode === "pages" ? pages : proposals).filter(
    (entry) => entry.title.toLocaleLowerCase().includes(filter.trim().toLocaleLowerCase()),
  ));
  let scopeName = $derived(scope === "global" ? $t("wiki.global") : projectName || project);
  let hasEntries = $derived((mode === "pages" ? pages : proposals).length > 0);
  let showReader = $derived(editing || creating || (mode === "pages" ? current : proposal) || entries.length);
  let dirty = $derived((editing || creating) && (creating ? !!(title || body) : title !== base?.title || body !== base?.body_md));
  let seq = 0;
  function guard(action) { if (dirty || busy) { if (dirty && !busy) pendingLeave = action; return false; } action(); return true; }
  $effect(() => { onleaveguard(guard); });
  onDestroy(() => onleaveguard(null));
  function beforeUnload(event) { if (dirty) { event.preventDefault(); event.returnValue = ""; } }
  function change(action) { guard(() => { editing = false; creating = false; confirmingDelete = false; error = ""; notice = ""; action(); }); }
  async function load() {
    const request = ++seq, target = scopeKey;
    loading = true; error = "";
    const [pageResult, proposalResult] = await Promise.allSettled([api.wikiList(target), api.wikiProposals(target)]);
    if (request !== seq) return;
    pages = pageResult.status === "fulfilled" ? pageResult.value : [];
    proposals = proposalResult.status === "fulfilled" ? proposalResult.value : [];
    if (selected === null && !creating) selected = mode === "pages" ? pages[0]?.slug ?? null : proposals[0]?.id ?? null;
    if (pageResult.status === "rejected" || proposalResult.status === "rejected") {
      error = [pageResult.status === "rejected" ? `${$t("knowledge.items")}: ${pageResult.reason.message}` : "", proposalResult.status === "rejected" ? `${$t("wiki.review")}: ${proposalResult.reason.message}` : ""].filter(Boolean).join(" · ");
    }
    loading = false;
  }
  $effect(() => { void scopeKey; void liveTick; load(); });
  function showDocument(id) {
    selected = id;
    fullDiff = false;
    if (mode === "pages") onroute({ scope, page: id });
    mobileReading = true;
    tick().then(() => readerHeading?.focus());
  }
  function followReference(event) {
    const slug = event.target.closest?.("[data-knowledge-page]")?.dataset.knowledgePage;
    if (slug && pageTitles.has(slug)) change(() => {
      filter = "";
      showDocument(slug);
    });
  }
  function showList() {
    change(() => {
      mobileReading = false;
      tick().then(() => filterField?.focus());
    });
  }
  function switchMode(value) {
    if (mode === value) return;
    change(() => {
      mode = value;
      filter = "";
      mobileReading = false;
      fullDiff = false;
      selected = value === "pages" ? pages[0]?.slug ?? null : proposals[0]?.id ?? null;
      onroute({ scope, page: value === "pages" ? selected : null });
    });
  }
  function switchScope(value) {
    if (scope === value) return;
    change(() => {
      seq++;
      scope = value;
      loading = true;
      pages = [];
      proposals = [];
      selected = null;
      filter = "";
      mobileReading = false;
      fullDiff = false;
      onroute({ scope, page: null });
    });
  }
  function changeExcerpts(segments) {
    const ranges = [];
    segments.forEach((segment, index) => {
      if (segment.type === "ctx") return;
      const start = Math.max(0, index - 2);
      const end = Math.min(segments.length, index + 3);
      const last = ranges.at(-1);
      if (last && last.end >= start) last.end = end;
      else ranges.push({ start, end });
    });
    return ranges.map(({ start, end }) => segments.slice(start, end));
  }
  function startEdit() { if (readOnly || !current) return; base = current; title = current.title; body = current.body_md; editing = true; notice = ""; }
  function cancelDelete() {
    confirmingDelete = false;
    deleteButton?.focus();
  }
  async function deleteDocument() {
    if (busy || readOnly || !current || !confirmingDelete) return;
    busy = true;
    error = "";
    notice = "";
    try {
      await api.wikiDelete(scopeKey, current.slug);
      confirmingDelete = false;
      filter = "";
      selected = null;
      mobileReading = false;
      await load();
      onroute({ scope, page: selected });
      notice = $t("knowledge.deleted");
      filterField?.focus();
      onchanged();
    } catch (e) {
      error = e.message;
    } finally {
      busy = false;
    }
  }
  function startCreate() { if (readOnly) return; change(() => { selected = null; title = ""; body = ""; creating = true; showDocument(null); }); }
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
      else {
        selected = result.slug || selected;
        onroute({ scope, page: selected });
      }
      await load(); onchanged();
    } catch (e) { error = e.status === 409 ? $t("wiki.editConflict") : e.message; }
    finally { busy = false; }
  }
  async function review(approve) {
    if (busy || readOnly || !proposal) return;
    busy = true; error = "";
    try {
      const position = proposals.indexOf(proposal);
      await api.wikiReview(proposal.id, approve);
      fullDiff = false;
      selected = (proposals[position + 1] ?? proposals[position - 1])?.id ?? null;
      await load();
      notice = $t(approve ? "knowledge.approved" : "knowledge.rejected");
      if (!proposal) mobileReading = false;
      onchanged();
    }
    catch (e) { error = e.message; }
    finally { busy = false; }
  }
</script>
<svelte:window onbeforeunload={beforeUnload} />
<section class="knowledge" aria-labelledby="knowledge-title">
  <header class="workspace-header">
    <h1 id="knowledge-title">{$t("knowledge.title")}</h1>
    {#if project}
      <div class="scope-picker">
        <SegmentedControl itemAria="pressed" variant="soft" ariaLabel={$t("wiki.scope")} value={scope}
          options={[{value:"global", label:$t("wiki.global")},{value:"project", label:projectName || project}]}
          onchange={switchScope} />
      </div>
    {:else}
      <span class="scope-name">{scopeName}</span>
    {/if}
  </header>

  {#if pendingLeave}<ConfirmBar role="alertdialog" focus ariaLabel={$t("wiki.unsavedTitle")} message={$t("wiki.unsaved")} confirmLabel={$t("wiki.discard")} cancelLabel={$t("wiki.keepEditing")} onconfirm={() => { const action = pendingLeave; pendingLeave = null; editing = false; creating = false; action?.(); }} oncancel={() => pendingLeave = null} />{/if}
  {#if error}<p role="alert" class="message error">{error}</p>{/if}
  {#if notice}<p role="status" class="message">{notice}</p>{/if}

  <div class="layout" class:reading={mobileReading}>
    <aside class="library">
      <div class="library-controls">
        <nav class="sections" aria-label={$t("knowledge.sections")}>
          <button type="button" aria-pressed={mode === "pages"} onclick={() => switchMode("pages")}>
            {$t("knowledge.documentsTab")}
          </button>
          <button type="button" aria-pressed={mode === "proposals"} onclick={() => switchMode("proposals")}>
            {$t("knowledge.proposalsTab")}
            {#if proposals.length}<span class="count">{proposals.length}</span>{/if}
          </button>
        </nav>
        <div class="library-toolbar">
          <label class="filter">
            <Search size={16} aria-hidden="true" />
            <input type="search" bind:value={filter} bind:this={filterField} aria-label={$t("knowledge.filter")} placeholder={$t("knowledge.filter")} />
          </label>
          {#if mode === "pages" && !readOnly}
            <button type="button" class="new" title={$t("knowledge.new")} aria-label={$t("knowledge.new")} onclick={startCreate}>
              <Plus size={18} aria-hidden="true" />
            </button>
          {/if}
        </div>
      </div>
      <nav class="entries" aria-label={$t(mode === "pages" ? "knowledge.items" : "wiki.review")} aria-busy={loading}>
        {#if loading && !entries.length}
          <p class="list-message" role="status">{$t("wiki.loading")}</p>
        {:else}
          {#each entries as entry (entry.slug && mode === "pages" ? entry.slug : entry.id)}
            {@const id = mode === "pages" ? entry.slug : entry.id}
            <button type="button" class="entry" aria-pressed={selected === id} onclick={() => change(() => showDocument(id))}>
              <span class="entry-icon">
                {#if mode === "pages"}<FileText size={17} aria-hidden="true" />{:else}<GitPullRequest size={17} aria-hidden="true" />{/if}
              </span>
              <span class="entry-text">
                <span>{entry.title}</span>
                {#if mode === "proposals"}<small>@{entry.author}</small>{/if}
              </span>
              <ChevronRight class="entry-chevron" size={15} aria-hidden="true" />
            </button>
          {:else}
            <p class="list-message" role="status">{$t(hasEntries ? "knowledge.noMatches" : mode === "pages" ? "knowledge.empty" : "wiki.noProposals")}</p>
          {/each}
        {/if}
      </nav>
    </aside>

    {#if showReader}
    <article class="reader" aria-label={$t("knowledge.title")}>
      {#if mobileReading}
        <button type="button" class="back" onclick={showList}><ArrowLeft size={17} aria-hidden="true" />{$t("knowledge.backToList")}</button>
      {/if}
      {#if editing || creating}
        <div class="document-header">
          <div class="title-block">
            <h2 tabindex="-1" bind:this={readerHeading}>{$t(creating ? "knowledge.new" : "wiki.edit")}</h2>
            <p class="byline">{$t("knowledge.inScope", { scope: scopeName })}</p>
          </div>
          <div class="actions">
            <button class="primary" disabled={busy || readOnly} onclick={save}>{$t("common.save")}</button>
            <button disabled={busy} onclick={() => change(() => { if (!current) mobileReading = false; })}>{$t("common.cancel")}</button>
          </div>
        </div>
        <div class="editor">
          <label class="editor-title">{$t("wiki.title")}<input bind:value={title} disabled={busy || readOnly} /></label>
          <div class="field-label">{$t("wiki.content")}</div>
          <MarkdownEditor value={body} rows={14} ariaLabel={$t("wiki.content")} oninput={(event) => body = event.currentTarget.value} />
        </div>
      {:else if mode === "pages" && current}
        <div class="document-header">
          <h2 tabindex="-1" bind:this={readerHeading}>{current.title}</h2>
          {#if !readOnly}
            <div class="actions">
              <button type="button" class="edit" disabled={confirmingDelete} onclick={startEdit}><Pencil size={15} aria-hidden="true" />{$t("wiki.edit")}</button>
              <button type="button" class="edit danger-quiet" bind:this={deleteButton} disabled={busy} aria-expanded={confirmingDelete}
                onclick={() => confirmingDelete ? cancelDelete() : confirmingDelete = true}><Trash2 size={15} aria-hidden="true" />{$t("knowledge.delete")}</button>
            </div>
          {/if}
        </div>
        {#if confirmingDelete}
          <ConfirmBar danger role="alertdialog" focus ariaLabel={$t("knowledge.confirmDelete", {title:current.title})}
            message={$t("knowledge.confirmDelete", {title:current.title})} confirmLabel={$t("knowledge.delete")}
            confirmClass="danger" confirmDisabled={busy} onconfirm={deleteDocument}>
            <button type="button" class="sm" disabled={busy} onclick={cancelDelete}>{$t("common.cancel")}</button>
          </ConfirmBar>
        {/if}
        <div class="md prose" role="presentation" onclick={followReference}>
          {@html renderKnowledgeMarkdown(current.body_md, current.title, pageTitles)}
        </div>
      {:else if mode === "proposals" && proposal}
        <div class="document-header">
          <div class="title-block">
            <h2 tabindex="-1" bind:this={readerHeading}>{proposal.title}</h2>
            <p class="byline">{$t("knowledge.inScope", { scope: scopeName })} · {$t("wiki.by")} @{proposal.author}</p>
          </div>
          {#if !readOnly}
            <div class="actions">
              <button disabled={busy} onclick={() => review(false)}>{$t("wiki.reject")}</button>
              <button class="primary" disabled={busy} onclick={() => review(true)}>{$t("wiki.approve")}</button>
            </div>
          {/if}
        </div>
        {#if proposal.current_body}
          <div class="diff-heading">
            <h3>{$t("wiki.reviewChange")}</h3>
            {#if excerpts.length}
              <button type="button" class="ghost" aria-pressed={fullDiff} onclick={() => fullDiff = !fullDiff}>
                {$t(fullDiff ? "knowledge.showChanges" : "knowledge.showFullDiff")}
              </button>
            {/if}
          </div>
          {#if !excerpts.length}
            <p class="empty-reader">{$t("knowledge.noBodyChanges")}</p>
          {:else if fullDiff}
            <DiffView segments={diff} variant="bordered" ariaLabel={$t("wiki.reviewChange")} />
          {:else}
            <div class="diff-excerpts">
              {#each excerpts as excerpt}
                <DiffView segments={excerpt} variant="bordered" ariaLabel={$t("wiki.reviewChange")} />
              {/each}
            </div>
          {/if}
        {:else}
          <div class="md prose">{@html renderKnowledgeMarkdown(proposal.body_md, proposal.title)}</div>
        {/if}
      {:else}
        <p class="empty-reader">{$t(mode === "pages" ? "knowledge.selectItem" : "knowledge.selectProposal")}</p>
      {/if}
    </article>
    {/if}
  </div>
</section>
<style>
  .knowledge { max-width: 1360px; margin-inline: auto; padding: clamp(16px, 3vw, 40px); }
  .workspace-header { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; margin-bottom: 20px; }
  .scope-picker { min-width: 0; max-width: 100%; }
  .scope-picker :global(button) { min-width: 0; white-space: normal; overflow-wrap: anywhere; }
  .scope-name { color: var(--text-secondary); }
  h1 { margin: 0; font-size: 1.65rem; line-height: 1.2; font-weight: 680; letter-spacing: -.025em; }
  .layout { display: grid; grid-template-columns: minmax(245px, 300px) minmax(0, 1fr); align-items: start; gap: 20px; }
  .library, .reader { min-width: 0; background: var(--surface); border: 1px solid var(--border); border-radius: 12px; }
  .library { position: sticky; top: 16px; display: flex; flex-direction: column; max-height: calc(100dvh - 112px); }
  .library-controls { padding: 8px 12px 12px; border-bottom: 1px solid var(--border); }
  .sections { display: flex; gap: 16px; border-bottom: 1px solid var(--border); margin-bottom: 12px; }
  .sections button { display: flex; gap: 6px; align-items: center; padding: 10px 2px; min-height: 40px; margin-bottom: -1px; border: 0; border-bottom: 2px solid transparent; border-radius: 0; background: transparent; color: var(--text-secondary); font-weight: 550; white-space: normal; }
  .sections button[aria-pressed="true"] { border-bottom-color: var(--accent); color: var(--text); }
  .sections button:hover { color: var(--text); }
  .count { border-radius: 99px; padding: 0 6px; background: var(--surface-3); color: var(--text); font-size: .75rem; font-variant-numeric: tabular-nums; }
  .library-toolbar, .filter { display: flex; align-items: center; gap: 8px; }
  .filter { flex: 1; min-width: 0; padding: 0 9px; background: var(--bg); color: var(--text-secondary); border: 1px solid var(--border-strong); border-radius: 7px; }
  .filter:focus-within { outline: 2px solid var(--accent); outline-offset: 1px; }
  .library .filter input[type="search"] { min-width: 0; width: 100%; padding: 7px 0; min-height: 36px; border: 0; border-radius: 0; background: transparent; outline: none; box-shadow: none; }
  .new { display: grid; place-items: center; flex: 0 0 38px; min-height: 38px; padding: 0; }
  .entries { display: flex; flex-direction: column; min-height: 0; gap: 2px; overflow-y: auto; padding: 7px; }
  .entries > * { flex: 0 0 auto; }
  .entry { display: grid; grid-template-columns: 19px minmax(0, 1fr) 15px; align-items: start; gap: 8px; width: 100%; text-align: left; min-height: 42px; margin: 0; padding: 10px 8px; border: 1px solid transparent; border-radius: 7px; background: transparent; white-space: normal; line-height: 1.4; }
  .entry:hover { background: var(--surface-2); }
  .entry[aria-pressed="true"] { background: var(--accent-soft); border-color: color-mix(in srgb, var(--accent) 45%, transparent); }
  .entry[aria-pressed="true"] .entry-text { font-weight: 650; }
  .entry-icon, .entry :global(.entry-chevron), small, .list-message, .byline, .empty-reader { color: var(--text-secondary); }
  .entry-icon, .entry :global(.entry-chevron) { margin-top: 1px; }
  .entry-text { overflow-wrap: anywhere; }
  .entry-text small { display: block; margin-top: 4px; font-size: .78rem; font-weight: 400; }
  .list-message, .message { margin: 0; padding: 10px 12px; }
  .message { margin-bottom: 12px; background: var(--surface); border: 1px solid var(--border); border-radius: 8px; }
  .error { color: var(--danger); }
  .reader { padding: clamp(18px, 3vw, 42px); min-height: 230px; }
  .document-header { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px 20px; flex-wrap: wrap; margin-bottom: 23px; padding-bottom: 20px; border-bottom: 1px solid var(--border); }
  .title-block, .document-header > h2 { flex: 1 1 290px; min-width: 0; }
  h2 { margin: 0; max-width: 32ch; color: var(--text); font-size: clamp(1.45rem, 2.45vw, 2.1rem); line-height: 1.18; letter-spacing: -.024em; font-weight: 680; overflow-wrap: anywhere; }
  h3 { margin: 0 0 12px; font-size: 1rem; font-weight: 650; }
  .byline { margin: 8px 0 0; font-size: .875rem; overflow-wrap: anywhere; }
  .edit, .back { display: inline-flex; gap: 7px; align-items: center; }
  .actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
  .prose { max-width: 70ch; font-size: 1rem; line-height: 1.7; overflow-wrap: anywhere; }
  .prose :global(p) { margin-block: 0 1em; }
  .prose :global(h3), .prose :global(h4) { margin-top: 1.6em; margin-bottom: .45em; font-size: 1.15em; color: var(--text); }
  .prose :global(pre) { padding: 14px 16px; margin-block: 1em; }
  .prose :global(pre code) { font-size: .85em; }
  .prose :global(.knowledge-reference) { display: inline; min-height: 0; padding: 0; border: 0; background: transparent; color: var(--accent); text-decoration: underline; text-underline-offset: .15em; white-space: normal; }
  .editor-title, .field-label { display: block; margin-bottom: 10px; }
  .editor-title input { display: block; width: 100%; margin-block: 6px 16px; }
  .empty-reader { margin: 0; }
  .diff-heading { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 12px; }
  .diff-heading h3 { margin: 0; }
  .diff-excerpts { display: grid; gap: 10px; }
  .back { display: none; }
  @media (max-width: 760px) {
    .layout { grid-template-columns: minmax(0, 1fr); }
    .library { position: static; max-height: none; }
    .entries { overflow: visible; }
    .layout:not(.reading) .reader, .layout.reading .library { display: none; }
    .back { display: inline-flex; margin-bottom: 18px; }
    .document-header { gap: 14px; padding-bottom: 14px; margin-bottom: 18px; }
    .title-block, .document-header > h2 { flex-basis: 100%; }
  }
</style>
