<script>
  import { tick } from "svelte";
  import AutoTextarea from "./AutoTextarea.svelte";
  import { api } from "./api.js";
  import { isImageAttachment } from "./lib/attachments.js";
  import { t } from "./lib/i18n.js";

  let { ref, me = null, readOnly = false, liveTick = 0, relations = {}, onopen, onfeedback, onattachment, focusRequested = false, onfocused } = $props();
  let findings = $state([]);
  let loading = $state(true);
  let error = $state("");
  let busy = $state(false);
  let selected = $state(null);
  let decision = $state("");
  let followup = $state("");
  let reason = $state("");
  let target = $state("");
  let confirmation = $state(null);
  let formError = $state("");
  let heading = $state();
  let visitedFromInbox = $state(false);
  let stageHeading = $state();
  let generation = 0;
  let loadedRef;
  const openFindings = $derived(findings.filter((finding) => finding.status === "open"));
  const resolvedFindings = $derived(findings.filter((finding) => finding.status !== "open"));
  const canDecide = $derived(me?.kind === "human" && !readOnly);

  async function load(targetRef) {
    const current = ++generation;
    if (loadedRef !== targetRef) loading = true;
    error = "";
    try {
      let offset = 0;
      const all = [];
      do {
        const page = await api.evaluations(targetRef, offset);
        if (current !== generation) return;
        all.push(...page.items);
        offset = page.next_offset ?? null;
      } while (offset !== null);
      findings = all;
      loadedRef = targetRef;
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

  $effect(() => {
    if (!focusRequested) return;
    visitedFromInbox = true;
    const target = heading;
    if (!target) return;
    const frame = requestAnimationFrame(() => {
      target.focus({ preventScroll: true });
      target.scrollIntoView({ block: "start" });
      onfocused?.();
    });
    return () => cancelAnimationFrame(frame);
  });

  function proposalFor(finding) {
    if (finding.followup_proposal) return finding.followup_proposal;
    // Legacy findings can name their follow-up in the notes. Require both a
    // specific reference in that wording and an accessible matching relation.
    const refs = new Set(
      Array.from(
        (finding.notes_md || "").matchAll(/(?:^|[.!?\n]\s*)(?:Uitgewerkt in|Worked out in|Follow-up ticket:|Vervolgticket:)\s+`?([A-Z0-9_][A-Z0-9_-]*-\d+)\b/gi),
        (match) => match[1].toUpperCase(),
      ),
    );
    if (refs.size !== 1) return null;
    const match = Object.values(relations).flat().find((item) => refs.has(item.ref.toUpperCase()));
    return match ? { ...match, kind: "existing" } : null;
  }

  async function focusStage() {
    await tick();
    stageHeading?.focus();
  }

  function start(finding, proposal) {
    selected = finding.id;
    decision = "";
    reason = "";
    followup = "";
    target = proposal?.kind === "existing" ? proposal.ref || "" : "";
    confirmation = null;
    formError = "";
    focusStage();
  }

  async function cancel() {
    const id = selected;
    selected = null;
    await tick();
    document.getElementById(`evaluation-review-${id}`)?.focus();
  }

  async function preview(proposal) {
    formError = "";
    if (!decision || !reason.trim() || (decision === "accepted" && !followup)) {
      formError = $t("evaluation.required");
      return;
    }
    let linkedTicket = null;
    if (decision === "accepted" && followup === "linked") {
      const match = target.trim().toUpperCase();
      if (!/^[A-Z0-9_][A-Z0-9_-]{0,79}-\d+$/.test(match) || match === ref.toUpperCase()) {
        formError = $t("evaluation.targetError");
        return;
      }
      busy = true;
      try {
        linkedTicket = await api.item(match);
        if (linkedTicket.archived_at || linkedTicket.project_archived_at || linkedTicket.item_type === "guardrail") {
          formError = $t("evaluation.targetError");
          return;
        }
      } catch {
        formError = $t("evaluation.targetError");
        return;
      } finally {
        busy = false;
      }
    }
    if (decision === "accepted" && followup === "converted" && proposal?.kind === "existing") {
      formError = $t("evaluation.matchExists");
      return;
    }
    confirmation = {
      decision: decision === "accepted" ? followup : decision,
      reason: reason.trim(),
      ticket: linkedTicket,
    };
    focusStage();
  }

  async function save() {
    if (busy || !canDecide || !confirmation) return;
    busy = true;
    formError = "";
    const { ticket, ...body } = confirmation;
    try {
      const saved = await api.decideEvaluation(ref, selected, {
        ...body, ...(ticket ? { followup_ref: ticket.ref } : {}),
      });
      // Keep the new history visible immediately, even if the refresh fails.
      findings = findings.map((finding) => finding.id === saved.id ? saved : finding);
      selected = null;
      await tick();
      heading?.focus();
      await load(ref);
    } catch (e) {
      formError = `${$t("evaluation.saveError")} ${e.message || ""}`;
    } finally {
      busy = false;
    }
  }
</script>

{#snippet ticketLink(ticket)}
  <button type="button" class="link" onclick={() => onopen?.(ticket.ref)}>{ticket.ref}</button>
  {#if ticket.title}<span>{ticket.title}</span>{/if}
  {#if ticket.state}<span class="state">{$t("detail.relatedStatus", { state: ticket.state })}</span>{/if}
{/snippet}

{#snippet findingCard(finding)}
  {@const proposal = proposalFor(finding)}
  {@const attachments = finding.evidence_attachments || []}
  <article class="finding">
    <h4>{finding.title}</h4>
    <p class="meta">{$t(`evaluation.${finding.category}`)} · {$t(`evaluation.${finding.status}`)}</p>
    {#if finding.notes_md}
      <p class="finding-text"><strong>{$t("evaluation.notes")}</strong> {finding.notes_md}</p>
    {/if}
    <div class="evidence">
      <strong>{$t("evaluation.evidence")}</strong>
      {#if finding.evidence_md}<p class="finding-text">{finding.evidence_md}</p>{/if}
      {#if attachments.length}
        <ul class="attachments">
          {#each attachments as attachment (attachment.id)}
            <li>
              <a href={attachment.url} target="_blank" rel="noopener noreferrer" onclick={(event) => {
                if (!onattachment || !isImageAttachment(attachment) || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
                event.preventDefault();
                onattachment({ src: attachment.url, alt: attachment.filename });
              }}>
                {#if isImageAttachment(attachment)}
                  <img src={attachment.url} alt="" loading="lazy" />
                {/if}
                <span>{attachment.filename}</span>
              </a>
            </li>
          {/each}
        </ul>
      {/if}
      {#if attachments.length < (finding.evidence_attachment_ids?.length || 0)}
        <p class="meta">{$t("evaluation.evidenceMissing")}</p>
      {:else if !attachments.length}
        <p class="meta">{$t(finding.evidence_md ? "evaluation.evidenceUnverified" : "evaluation.evidenceNone")}</p>
      {/if}
    </div>

    {#if finding.followup_ref}
      <div class="follow-up">
        <strong>{$t("evaluation.confirmedTicket")}</strong>
        <div class="ticket">{@render ticketLink({ ref: finding.followup_ref, title: finding.followup_title, state: finding.followup_state })}</div>
      </div>
    {:else if finding.status === "linked" || finding.status === "converted"}
      <p>{$t("evaluation.followupUnavailable")}</p>
    {/if}
    {#if proposal?.kind === "existing" && !finding.followup_ref}
      <div class="follow-up">
        <strong>{$t("evaluation.proposedTicket")}</strong>
        {#if proposal.ref}
          <div class="ticket">{@render ticketLink(proposal)}</div>
        {:else}
          <p>{$t("evaluation.followupUnavailable")}</p>
        {/if}
      </div>
    {:else if proposal?.kind === "draft" && !finding.followup_ref}
      <div class="follow-up">
        <strong>{$t("evaluation.proposedDraft")}</strong>
        <p>{proposal.title}</p>
        {#if proposal.description_md}<p class="finding-text">{proposal.description_md}</p>{/if}
        {#if proposal.plan_md}
          <details>
            <summary>{$t("evaluation.proposedPlan")}</summary>
            <p class="finding-text">{proposal.plan_md}</p>
          </details>
        {/if}
      </div>
    {/if}

    {#if finding.decisions?.length}
      <details>
        <summary>{$t("evaluation.history")}</summary>
        <ol>
          {#each finding.decisions as entry}
            <li>
              {$t(`evaluation.${entry.decision}`)}
              {#if entry.reason} · {entry.reason}{/if}
              {#if entry.decided_by} · {$t("evaluation.by")} {entry.decided_by}{/if}
              · {entry.decided_at}
              {#if entry.followup_ref}
                <div class="ticket">{@render ticketLink({ ref: entry.followup_ref, title: entry.followup_title, state: entry.followup_state })}</div>
              {/if}
            </li>
          {/each}
        </ol>
      </details>
    {/if}

    {#if canDecide && (finding.status === "open" || onfeedback)}
      <div class="actions">
        {#if finding.status === "open" && selected !== finding.id}
          <button type="button" id={`evaluation-review-${finding.id}`} disabled={busy} onclick={() => start(finding, proposal)}>{$t("evaluation.review")}</button>
        {/if}
        {#if onfeedback}
          <button type="button" onclick={() => onfeedback(finding)} title={$t("evaluation.feedbackHint")}>{$t("evaluation.feedback")}</button>
        {/if}
      </div>
    {/if}
    {#if canDecide && finding.status === "open" && selected === finding.id}
      <div class="review">
        {#if confirmation}
          <h5 bind:this={stageHeading} tabindex="-1">{$t("evaluation.confirmHeading")}</h5>
          <p>{$t(`evaluation.effect.${confirmation.decision}`, { ref: confirmation.ticket?.ref, title: proposal?.kind === "draft" ? proposal.title : finding.title })}</p>
          {#if confirmation.ticket}<div class="ticket">{@render ticketLink(confirmation.ticket)}</div>{/if}
          <p class="finding-text"><strong>{$t("evaluation.reason")}</strong> {confirmation.reason}</p>
        {:else}
          <h5 bind:this={stageHeading} tabindex="-1">{$t("evaluation.review")}</h5>
          <fieldset disabled={busy}>
            <legend>{$t("evaluation.action")}</legend>
            <label>
              <input type="radio" name={`decision-${finding.id}`} value="accepted" bind:group={decision} />
              <span><strong>{$t("evaluation.accept")}</strong><small>{$t("evaluation.acceptHint")}</small></span>
            </label>
            <label>
              <input type="radio" name={`decision-${finding.id}`} value="rejected" bind:group={decision} />
              <span><strong>{$t("evaluation.reject")}</strong><small>{$t("evaluation.effect.rejected")}</small></span>
            </label>
            <label>
              <input type="radio" name={`decision-${finding.id}`} value="open" bind:group={decision} />
              <span><strong>{$t("evaluation.keep")}</strong><small>{$t("evaluation.effect.open")}</small></span>
            </label>
          </fieldset>
          {#if decision === "accepted"}
            <fieldset disabled={busy}>
              <legend>{$t("evaluation.followupChoice")}</legend>
              <label>
                <input type="radio" name={`followup-${finding.id}`} value="linked" bind:group={followup} />
                <span>{$t("evaluation.link")}</span>
              </label>
              {#if proposal?.kind !== "existing"}
                <label>
                  <input type="radio" name={`followup-${finding.id}`} value="converted" bind:group={followup} />
                  <span>{$t("evaluation.convert")}</span>
                </label>
              {:else}
                <p class="meta">{$t(proposal.ref ? "evaluation.matchExists" : "evaluation.followupUnavailable")}</p>
              {/if}
              {#if followup === "linked"}
                <label class="form-field">{$t("evaluation.target")}<input type="text" bind:value={target} spellcheck="false" autocomplete="off" /></label>
              {/if}
            </fieldset>
          {/if}
          <label class="form-field">{$t("evaluation.reason")}<AutoTextarea class="full" bind:value={reason} disabled={busy} /></label>
        {/if}
        {#if formError}<p role="alert">{formError}</p>{/if}
        <div class="actions">
          {#if confirmation}
            <button type="button" class="primary" disabled={busy} onclick={save}>{$t("evaluation.confirm")}</button>
            <button type="button" disabled={busy} onclick={() => { confirmation = null; formError = ""; focusStage(); }}>{$t("evaluation.back")}</button>
          {:else}
            <button type="button" disabled={busy} onclick={() => preview(proposal)}>{$t("evaluation.preview")}</button>
          {/if}
          <button type="button" disabled={busy} onclick={cancel}>{$t("evaluation.cancel")}</button>
        </div>
      </div>
    {/if}
  </article>
{/snippet}

{#if visitedFromInbox || error || findings.length > 0}
  <section aria-labelledby="evaluation-findings-heading">
    <h3 id="evaluation-findings-heading" bind:this={heading} tabindex="-1">{$t("evaluation.title")}</h3>
    {#if loading}<p role="status">{$t("evaluation.loading")}</p>
    {:else if error}<p role="alert">{$t("evaluation.loadError")} {error}</p><button type="button" onclick={() => load(ref)}>{$t("evaluation.retry")}</button>
    {:else if findings.length === 0}<p>{$t("evaluation.empty")}</p>
    {:else}
      <p class="counts" aria-live="polite">{$t("evaluation.counts", { open: openFindings.length, resolved: resolvedFindings.length })}</p>
      {#if openFindings.length}
        <p class="meta">{$t("evaluation.reviewSeparate")}</p>
        {#if me?.kind !== "human"}<p class="meta">{$t("evaluation.humanOnly")}</p>{/if}
      {/if}
      {#each openFindings as finding (finding.id)}{@render findingCard(finding)}{/each}
      {#if resolvedFindings.length}<details><summary>{$t("evaluation.all")}</summary>{#each resolvedFindings as finding (finding.id)}{@render findingCard(finding)}{/each}</details>{/if}
    {/if}
  </section>
{/if}

<style>
  section { margin-bottom: var(--space-4); padding: var(--space-3); background: var(--surface-2); border: 1px solid var(--border); border-radius: var(--radius-sm); overflow-wrap: anywhere; }
  .finding { border-top: 1px solid var(--border); margin-top: var(--space-3); padding-top: var(--space-2); }
  h3, h4, h5, p { margin: var(--space-2) 0; }
  h3 { margin-top: 0; scroll-margin-block-start: 6rem; }
  .meta, small { color: var(--text-secondary); }
  .finding-text { white-space: pre-wrap; }
  .finding-text strong { display: block; }
  .follow-up, .evidence, details { margin-top: var(--space-2); }
  .ticket, .actions { display: flex; flex-wrap: wrap; align-items: baseline; gap: var(--space-1) var(--space-2); }
  .actions { margin-top: var(--space-2); }
  .link { text-decoration: underline; padding: 0; background: none; border: 0; color: var(--accent); }
  .state { color: var(--text-secondary); }
  .attachments { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 8rem), 1fr)); gap: var(--space-2); padding: 0; list-style: none; }
  .attachments a { display: block; }
  .attachments img { display: block; max-width: 100%; max-height: 7rem; margin-bottom: var(--space-1); border-radius: var(--radius-sm); }
  .review { margin-top: var(--space-2); padding: var(--space-2); border: 1px solid var(--border); border-radius: var(--radius-sm); }
  fieldset { min-width: 0; margin: var(--space-2) 0; }
  legend { font-weight: 600; }
  label { display: flex; align-items: baseline; gap: var(--space-2); margin: var(--space-2) 0; }
  small, .form-field { display: block; }
  .form-field input { display: block; width: 100%; }
  summary { cursor: pointer; }
</style>
