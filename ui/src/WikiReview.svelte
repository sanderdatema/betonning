<script>
  import { t as tr } from "./lib/i18n.js";
  import { api } from './api.js';
  import DiffView from './DiffView.svelte';
  import { lineDiff } from './lib/diff.js';
  import { renderMarkdown } from './lib/markdown.js';
  let { readOnly = false, project = null, liveTick = 0, onchanged = () => {} } = $props();
  let proposals = $state([]), error = $state(''), busy = $state(false);
  let seq = 0;
  async function load() {
    const mine = ++seq;
    try { const rows = await api.wikiProposals(project); if (mine === seq) proposals = rows; }
    catch (e) { if (mine === seq) error = e.message; }
  }
  $effect(() => { void project; void liveTick; load(); });
  async function review(id, approve) {
    if (readOnly) return;
    busy = true; error = '';
    try { await api.wikiReview(id, approve); await load(); onchanged(); }
    catch (e) { error = e.message; }
    finally { busy = false; }
  }
</script>
{#if error}<p role="alert">{error}</p>{/if}
{#if proposals.length}
  <aside aria-label={$tr("wiki.review")} class="wiki-review">
    <strong>{$tr(proposals.length === 1 ? "wiki.reviewOne" : "wiki.reviewMany", {count: proposals.length})}</strong>
    {#each proposals as proposal (proposal.id)}
      <details>
        <summary><strong>{proposal.title}</strong><span>{$tr("wiki.by")} @{proposal.author}</span></summary>
        <div class="proposal-content">
          <p class="proposal-note">{$tr("wiki.reviewNote", {slug: proposal.slug})}</p>
          {#if proposal.current_body}
            <h3>{$tr("wiki.reviewChange")}</h3>
            <DiffView segments={lineDiff(proposal.current_body, proposal.body_md)} variant="bordered" ariaLabel={$tr("wiki.reviewChange")} />
          {:else}
            <h3>{$tr("wiki.proposedContent")}</h3>
            <div class="proposal-body md">{@html renderMarkdown(proposal.body_md)}</div>
          {/if}
        </div>
        <button class="primary" disabled={readOnly || busy} onclick={() => review(proposal.id, true)}>{$tr("wiki.approve")}</button>
        <button disabled={readOnly || busy} onclick={() => review(proposal.id, false)}>{$tr("wiki.reject")}</button>
      </details>
    {/each}
  </aside>
{/if}
<style>
  .wiki-review { padding: var(--space-3); margin-bottom: var(--space-3); border: 1px solid var(--border); border-radius: var(--radius-sm); }
  details { border-top: 1px solid var(--border); padding: var(--space-3) 0; margin-top: var(--space-2); }
  summary { cursor: pointer; }
  summary span { color: var(--text-secondary); font-size: var(--text-sm); margin-left: var(--space-2); }
  .proposal-content { padding: 0 var(--space-2); }
  .proposal-note { color: var(--text-secondary); font-size: var(--text-sm); }
  h3 { font-size: var(--text-sm); margin: var(--space-3) 0 var(--space-2); }
  .proposal-body { overflow-wrap: anywhere; padding: var(--space-3); border: 1px solid var(--border); border-radius: var(--radius-md); }
  button { margin-top: var(--space-2); }
</style>
