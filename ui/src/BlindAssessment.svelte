<script>
  import { api } from "./api.js";
  import { t } from "./lib/i18n.js";

  let { itemRef, pending, readOnly, states, busy, onapprove } = $props();

  let assessment = $state(null);
  let picked = $state("");
  let error = $state("");
  let saving = $state(false);
  let approvalState = $state("");
  const completedStates = $derived((states || []).filter(state => state.group === "completed"));
  const approval = $derived(
    completedStates.find(state => state.name === approvalState)?.name ?? completedStates[0]?.name,
  );

  $effect(() => {
    const ref = itemRef;
    const handoffPending = pending;
    let active = true;
    api.assessment(ref).then(data => {
      if (active) assessment = data;
    }).catch(err => {
      if (!active) return;
      assessment = null;
      error = handoffPending && err.status !== 404 ? err.displayDetail || err.message : "";
    });
    return () => { active = false; };
  });

  async function submit(event) {
    event.preventDefault();
    if (!picked || readOnly || !pending || saving) return;
    saving = true;
    error = "";
    try {
      assessment = await api.submitAssessment(itemRef, picked);
    } catch (err) {
      error = err.displayDetail || err.message;
    } finally {
      saving = false;
    }
  }
</script>

{#if assessment}
  <section class="assessment" aria-labelledby="assessment-title">
    <h3 id="assessment-title">{$t("assessment.title")}</h3>
    <p class="criteria"><strong>{$t("assessment.criteria")}</strong> {assessment.criteria}</p>
    <form onsubmit={submit}>
      <fieldset disabled={readOnly || saving || !pending || !!assessment.result}>
        <legend>{$t("assessment.prompt")}</legend>
        {#each assessment.options as option, index (option.id)}
          {@const label = $t("assessment.option", { number: index + 1 })}
          <div class="option">
            <label>
              <input
                type="radio"
                name="assessment-option"
                value={option.id}
                checked={assessment.result ? assessment.result.selected_option_id === option.id : picked === option.id}
                onchange={() => { picked = option.id; }}
              />
              <span>{label}</span>
            </label>
            {#if option.kind === "text"}
              <p>{option.text}</p>
            {:else if option.kind === "image"}
              <img src={option.media_url} alt={label} />
            {:else}
              <audio src={option.media_url} controls preload="none" aria-label={label}></audio>
            {/if}
            {#if assessment.result?.correct_option_id === option.id}
              <strong class="answer-key">{$t("assessment.correctOption")}</strong>
            {/if}
          </div>
        {/each}
      </fieldset>
      {#if !assessment.result && pending}
        <button type="submit" class="primary sm" disabled={readOnly || saving || !picked}>
          {$t("assessment.submit")}
        </button>
      {/if}
    </form>
    {#if assessment.result}
      <p role="status" class="result">
        {$t(assessment.result.correct ? "assessment.correct" : "assessment.incorrect")}
      </p>
      {#if pending && approval}
        {#if completedStates.length > 1}
          <label>
            {$t("assessment.approvedStatus")}
            <select value={approval} onchange={(event) => { approvalState = event.currentTarget.value; }}>
              {#each completedStates as state (state.id)}
                <option value={state.name}>{state.name}</option>
              {/each}
            </select>
          </label>
        {/if}
        <button class="primary sm" disabled={readOnly || busy} onclick={() => onapprove(approval)}>
          {$t("assessment.approve")}
        </button>
      {/if}
    {/if}
  </section>
{/if}
{#if error}<p role="alert">{error}</p>{/if}

<style>
  .assessment, form, fieldset {
    display: grid;
    gap: 8px;
  }
  .assessment {
    min-width: 0;
    padding-block: 10px;
    border-block: 1px solid var(--border);
  }
  h3, p { margin: 0; }
  .criteria, .option p {
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }
  fieldset {
    margin: 0;
    padding: 0;
    border: 0;
    min-inline-size: 0;
  }
  legend { padding: 0; margin-bottom: 6px; }
  .option {
    min-width: 0;
    padding: 6px;
    border: 1px solid var(--border);
    border-radius: 6px;
  }
  .option label { display: flex; align-items: center; gap: 6px; }
  .option img { display: block; max-width: 100%; max-height: 240px; object-fit: contain; }
  .option audio { display: block; width: 100%; margin-top: 6px; }
  .answer-key, .result { font-weight: 600; }
  button { justify-self: start; }
</style>
