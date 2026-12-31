<script>
  import { onMount, tick, untrack } from "svelte";
  import { ArrowLeft, ArrowRight, Check, X } from "@lucide/svelte";
  import { t } from "./lib/i18n.js";
  import TourPractice from "./TourPractice.svelte";

  let { replay = false, onexit, onfinish } = $props();
  const steps = ["welcome", "projects", "board", "ticket", "agents", "detail", "review", "inbox", "knowledge", "settings"];
  let step = $state(0);
  let completed = $state(steps.map((_, i) => i === 0));
  let ticketTitle = $state(untrack(() => $t("tour.example")));
  let current = $derived(steps[step]);
  let last = $derived(step === steps.length - 1);
  let dialog;
  let heading;
  let content;
  let saving = $state(false);
  let failed = $state(false);

  onMount(() => {
    dialog.showModal();
    heading.focus();
    return () => dialog.close();
  });

  async function go(index) {
    failed = false;
    step = index;
    await tick();
    content.scrollTop = 0;
    heading.focus({ preventScroll: true });
  }

  function cancel(event) {
    event.preventDefault();
    if (replay) onexit();
  }

  async function advance() {
    if (saving || !completed[step]) return;
    if (!last) return go(step + 1);
    if (replay) return onexit();
    saving = true;
    failed = false;
    try {
      await onfinish();
    } catch {
      failed = true;
      saving = false;
    }
  }
</script>

<dialog class="tour" bind:this={dialog} oncancel={cancel} aria-labelledby="tour-title">
  <header>
    <strong id="tour-title">{$t("tour.title")}</strong>
    <span class="counter">{$t("tour.progress", { step: step + 1, total: steps.length })}</span>
    {#if replay}
      <button class="icon-btn" aria-label={$t("common.close")} onclick={onexit}><X size={18} /></button>
    {/if}
  </header>
  <div class="track"><div style:width={((step + 1) / steps.length) * 100 + "%"}></div></div>
  <aside aria-label={$t("tour.title")}>
    <ol>
      {#each steps as name, index}
        <li aria-current={index === step ? "step" : undefined}>
          <span aria-hidden="true">{#if index < step}<Check size={14} />{:else}{index + 1}{/if}</span>
          {$t(`tour.${name}.label`)}
        </li>
      {/each}
    </ol>
  </aside>
  <section bind:this={content}>
    <h2 tabindex="-1" bind:this={heading}>{$t(`tour.${current}.title`)}</h2>
    <p>{$t(`tour.${current}.body`)}</p>
    <div class="instruction" class:done={completed[step] && step > 0} role="status">
      {#if completed[step] && step > 0}<Check size={18} />{:else}<ArrowRight size={18} />{/if}
      {$t(`tour.${current}.${completed[step] && step > 0 ? "result" : "task"}`)}
    </div>
    <div class="exercise">
      <div class="caption">{$t("tour.practice")}</div>
      <TourPractice {step} bind:completed bind:ticketTitle />
    </div>
  </section>
  <footer>
    {#if failed}<p class="error" role="alert">{$t("tour.saveError")}</p>{/if}
    {#if step > 0}
      <button class="ghost" disabled={saving} onclick={() => go(step - 1)}><ArrowLeft size={16} /> {$t("tour.back")}</button>
    {/if}
    <button class="primary" disabled={saving || !completed[step]} onclick={advance}>
      {$t(last ? "tour.finish" : step === 0 ? "tour.start" : "tour.next")}
      {#if last}<Check size={16} />{:else}<ArrowRight size={16} />{/if}
    </button>
  </footer>
</dialog>

<style>
  :global(body:has(dialog.tour[open])) { overflow: hidden; }
  dialog {
    width: min(870px, 96vw); max-width: none; max-height: min(790px, 94dvh);
    margin: auto; padding: 0; border: 0; border-radius: 18px; overflow: hidden;
    background: var(--surface); color: var(--text); box-shadow: var(--sh-lg);
  }
  dialog[open] {
    display: grid; grid-template-columns: 232px minmax(0, 1fr);
    grid-template-rows: auto auto minmax(0, 1fr) auto;
  }
  dialog::backdrop { background: rgb(12 18 26 / 72%); }
  header, footer { grid-column: 1 / -1; display: flex; align-items: center; gap: 12px; padding: 15px 24px; }
  header strong { font-size: var(--text-lg); }
  .counter { margin-left: auto; white-space: nowrap; color: var(--text-secondary); font-variant-numeric: tabular-nums; }
  .track { grid-column: 1 / -1; background: var(--border); }
  .track div { height: 4px; background: var(--accent); }
  aside { background: var(--bg); padding: 18px 12px; overflow: auto; }
  ol { list-style: none; margin: 0; padding: 0; }
  li { display: flex; gap: 10px; align-items: center; padding: 9px; color: var(--text-secondary); font-size: var(--text-base); }
  li span { width: 23px; height: 23px; border: 1px solid var(--border-strong); border-radius: 50%; display: grid; place-items: center; flex-shrink: 0; font-size: var(--text-sm); }
  li[aria-current] { border-radius: 8px; background: var(--accent-soft); color: var(--text); font-weight: 650; }
  li[aria-current] span { background: var(--accent); color: var(--accent-text); border-color: var(--accent); }
  section { min-width: 0; overflow-y: auto; padding: 28px 32px; }
  h2 { margin: 0; font-size: clamp(22px, 3vw, 28px); line-height: 1.18; letter-spacing: -.025em; outline: none; }
  p { margin: 10px 0 0; line-height: 1.5; font-size: 15px; }
  .exercise { margin: 16px 0 0; padding: 16px; border: 1px solid var(--border); background: var(--bg); border-radius: 12px; }
  .caption { color: var(--text-secondary); font-weight: 600; font-size: var(--text-sm); margin-bottom: 12px; }
  .instruction { margin-top: 16px; display: flex; gap: 8px; align-items: flex-start; font-weight: 500; }
  .instruction :global(svg) { flex-shrink: 0; margin-top: 2px; color: var(--accent); }
  .instruction.done :global(svg) { color: var(--success); }
  footer { border-top: 1px solid var(--border); flex-wrap: wrap; }
  footer button { min-height: 42px; }
  footer .primary { margin-left: auto; }
  footer .error { width: 100%; margin: 0; }
  @media (max-width: 770px), (max-height: 570px) {
    dialog { width: 100%; height: 100dvh; max-height: 100dvh; border-radius: 0; }
    dialog[open] { grid-template-columns: minmax(0, 1fr); }
    aside { display: none; }
    section { padding: 20px 16px; }
    .exercise { padding: 12px; }
    header, footer { padding: 12px; gap: 6px; }
    header strong { font-size: var(--text-md); }
    .counter, footer button { font-size: var(--text-base); }
    footer { padding-bottom: max(12px, env(safe-area-inset-bottom)); }
  }
</style>
