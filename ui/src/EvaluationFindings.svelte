<script>
  import AutoTextarea from "./AutoTextarea.svelte";
  import { api } from "./api.js";
  import { t } from "./lib/i18n.js";

  let { ref, me = null, readOnly = false, liveTick = 0, onopen } = $props();
  let findings = $state([]);
  let loading = $state(true);
  let error = $state("");
  let saving = $state(false);
  let selected = $state(null);
  let decision = $state("");
  let reason = $state("");
  let target = $state("");
  let confirming = $state(false);
  let formError = $state("");
  let generation = 0;
  const openFindings = $derived(findings.filter((finding) => finding.status === "open"));
  const resolvedFindings = $derived(findings.filter((finding) => finding.status !== "open"));

  async function load(targetRef) {
    const current = ++generation;
    loading = true;
    error = "";
    try {
      let offset = 0;
      const all = [];
      do {
        const page = await api.evaluations(targetRef, offset);
        all.push(...page.items);
        offset = page.next_offset ?? null;
      } while (offset !== null);
      if (current === generation) findings = all;
    } catch (e) {
      if (current === generation) error = e.message || $t("evaluation.loadError");
    } finally {
      if (current === generation) loading = false;
    }
  }

  $effect(() => {
    const targetRef = ref;
    liveTick;
    load(targetRef);
    return () => { generation++; };
  });

  function start(finding) {
    selected = finding.id;
    decision = "";
    reason = "";
    target = "";
    confirming = false;
    formError = "";
  }
  function review() {
    if (!decision || !reason.trim() || (decision === "linked" && !target.trim())) {
      formError = $t("evaluation.required");
      return;
    }
    formError = "";
    confirming = true;
  }
  async function save() {
    if (saving || me?.kind !== "human" || readOnly) return;
    saving = true;
    formError = "";
    try {
      await api.decideEvaluation(ref, selected, {
        decision, reason: reason.trim(), ...(decision === "linked" ? { followup_ref: target.trim() } : {}),
      });
      selected = null;
      await load(ref);
    } catch (e) {
      formError = `${$t("evaluation.saveError")} ${e.message || ""}`;
      confirming = false;
    } finally {
      saving = false;
    }
  }
</script>

{#snippet findingCard(finding)}
  <article class="finding">
    <h4>{finding.title}</h4>
    <p><strong>{$t(`evaluation.${finding.category}`)}</strong> · {$t(`evaluation.${finding.status}`)}{#if !finding.decisions?.length} · {$t("evaluation.unreviewed")}{/if}</p>
    {#if finding.origin}<p><strong>{$t("evaluation.origin")}:</strong> {finding.origin}</p>{/if}
    {#if finding.notes_md}<p><strong>{$t("evaluation.notes")}:</strong> {finding.notes_md}</p>{/if}
    {#if finding.evidence_md}<p><strong>{$t("evaluation.evidence")}:</strong> {finding.evidence_md}</p>{/if}
    {#if finding.followup_ref}<p><button class="link" onclick={() => onopen?.(finding.followup_ref)}>{finding.followup_ref}</button></p>{/if}
    {#if finding.decisions?.length}
      <details><summary>{$t("evaluation.history")}</summary>
        <ol>{#each finding.decisions as entry}
          <li>{$t(`evaluation.${entry.decision}`)} · {entry.reason} · {$t("evaluation.by")} {entry.decided_by} · {entry.decided_at}{#if entry.followup_ref} · {entry.followup_ref}{/if}</li>
        {/each}</ol>
      </details>
    {/if}
    {#if finding.status === "open" && me?.kind === "human" && !readOnly}
      {#if selected !== finding.id}
        <button type="button" onclick={() => start(finding)}>{$t("evaluation.review")}</button>
      {:else}
        <div class="review">
          <label>{$t("evaluation.action")}
            <select bind:value={decision} disabled={saving || confirming}>
              <option value="">{$t("evaluation.choose")}</option>
              <option value="open">{$t("evaluation.keep")}</option>
              <option value="rejected">{$t("evaluation.reject")}</option>
              <option value="linked">{$t("evaluation.link")}</option>
              <option value="converted">{$t("evaluation.convert")}</option>
            </select>
          </label>
          {#if decision === "linked"}<label>{$t("evaluation.target")}<input bind:value={target} disabled={saving || confirming} /></label>{/if}
          <label class="reason">{$t("evaluation.reason")}<AutoTextarea class="full" bind:value={reason} disabled={saving || confirming} /></label>
          {#if formError}<p role="alert">{formError}</p>{/if}
          {#if confirming}
            <p role="status">{$t(`evaluation.${decision}`)}: {reason}{#if decision === "linked"} · {target}{/if}</p>
            <button type="button" disabled={saving} onclick={save}>{$t("evaluation.confirm")}</button>
          {:else}
            <button type="button" disabled={saving} onclick={review}>{$t("evaluation.review")}</button>
          {/if}
          <button type="button" disabled={saving} onclick={() => { if (confirming) confirming = false; else selected = null; }}>{$t("evaluation.cancel")}</button>
        </div>
      {/if}
    {/if}
  </article>
{/snippet}

{#if error || findings.length > 0}
<section aria-label={$t("evaluation.title")}>
  <strong>{$t("evaluation.title")}</strong>
  {#if loading}<p role="status">{$t("evaluation.loading")}</p>
  {:else if error}<p role="alert">{$t("evaluation.loadError")} {error}</p><button type="button" onclick={() => load(ref)}>{$t("evaluation.retry")}</button>
  {:else if !findings.length}<p>{$t("evaluation.empty")}</p>
  {:else}
    {#each openFindings as finding (finding.id)}{@render findingCard(finding)}{/each}
    {#if resolvedFindings.length}<details><summary>{$t("evaluation.all")}</summary>{#each resolvedFindings as finding (finding.id)}{@render findingCard(finding)}{/each}</details>{/if}
    {#if openFindings.length && me?.kind !== "human"}<p>{$t("evaluation.humanOnly")}</p>{/if}
  {/if}
</section>
{/if}

<style>
  section { margin-bottom: var(--space-4); padding: var(--space-3); background: var(--surface-2); border: 1px solid var(--border); border-radius: var(--radius-sm); overflow-wrap: anywhere; }
  .finding { border-top: 1px solid var(--border); margin-top: var(--space-2); padding-top: var(--space-2); }
  h4, p { margin: var(--space-2) 0; white-space: pre-wrap; }
  .review { margin-top: var(--space-2); }
  label { display: block; margin: var(--space-2) 0; }
  input, select, .reason :global(textarea) { display: block; width: 100%; }
  summary { cursor: pointer; }
  .link { text-decoration: underline; }
</style>
