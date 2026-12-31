<script>
  import { onMount, tick } from "svelte";
  import { ArrowRight, Check } from "@lucide/svelte";
  import { t } from "./lib/i18n.js";

  let { step = $bindable(0), onfinish } = $props();
  const steps = ["board", "ticket", "inbox"];
  const current = $derived(steps[step]);
  let dialog;
  let next;
  let target = $state(null);
  let saving = $state(false);
  let failed = $state(false);

  function position() {
    const rect = document.querySelector(".tour-target")?.getBoundingClientRect();
    target = rect?.width && rect.top >= 0 && rect.bottom < window.innerHeight ? rect : null;
  }

  onMount(() => {
    dialog.showModal();
    const observer = new ResizeObserver(position);
    const workspace = document.querySelector(".workspace");
    observer.observe(workspace);
    // The board can arrive after the account and tour have loaded.
    const targets = new MutationObserver(position);
    targets.observe(workspace, { childList: true, subtree: true, attributes: true, attributeFilter: ["class"] });
    return () => { targets.disconnect(); observer.disconnect(); dialog.close(); };
  });

  $effect(() => {
    step;
    const frame = requestAnimationFrame(position);
    return () => cancelAnimationFrame(frame);
  });

  async function advance() {
    if (saving) return;
    if (step < steps.length - 1) {
      step++;
      return;
    }
    saving = true;
    failed = false;
    try {
      await onfinish();
    } catch {
      failed = true;
      saving = false;
      await tick();
      next?.focus();
    }
  }
</script>

<svelte:window onresize={position} />
<dialog class="tour" bind:this={dialog} oncancel={(event) => event.preventDefault()} aria-labelledby="tour-heading" aria-describedby="tour-description">
  {#if target}
    <div class="spotlight" aria-hidden="true"
      style:left={target.left - 4 + "px"} style:top={target.top - 4 + "px"}
      style:width={target.width + 8 + "px"} style:height={target.height + 8 + "px"}></div>
  {:else}
    <div class="shade"></div>
  {/if}
  <div class="guide">
    <div class="progress">{$t("tour.title")} <span>{step + 1} / {steps.length}</span></div>
    <div class="steps" aria-hidden="true">
      {#each steps as name, index}<span class:filled={index <= step}></span>{/each}
    </div>
    <div aria-live="polite" aria-atomic="true">
      <h2 id="tour-heading">{$t(`tour.${current}.title`)}</h2>
      <p id="tour-description">{$t(`tour.${current}.body`)}</p>
    </div>
    {#if failed}<p class="error" role="alert">{$t("tour.saveError")}</p>{/if}
    <div class="actions">
      {#if step > 0}
        <button class="ghost" disabled={saving} onclick={() => { failed = false; step--; next.focus(); }}>{$t("tour.back")}</button>
      {/if}
      <button class="primary" bind:this={next} disabled={saving} onclick={advance}>
        {#if step === steps.length - 1}{$t("tour.finish")} <Check size={17} />
        {:else}{$t("tour.next")} <ArrowRight size={17} />{/if}
      </button>
    </div>
  </div>
</dialog>

<style>
  :global(body:has(dialog.tour[open])) { overflow: hidden; }
  dialog { position: fixed; inset: 0; margin: 0; padding: 16px; width: 100%; max-width: none; height: 100%; max-height: none; background: transparent; border: 0; color: var(--text); overflow: hidden; }
  dialog[open] { display: grid; place-items: center; }
  dialog::backdrop { background: transparent; }
  .shade, .spotlight { position: absolute; }
  .shade { inset: 0; background: rgb(12 18 26 / 72%); }
  .spotlight { border-radius: 12px; box-shadow: 0 0 0 3px var(--accent), 0 0 0 5px white, 0 0 0 200vmax rgb(12 18 26 / 72%); }
  .guide { position: relative; width: min(440px, 100%); background: var(--surface); padding: clamp(20px, 4vw, 32px); border-radius: 18px; box-shadow: var(--sh-lg); max-height: 100%; overflow: auto; }
  .progress, .steps, .actions { display: flex; align-items: center; gap: 8px; }
  .progress { justify-content: space-between; font-weight: 600; color: var(--text-secondary); font-size: var(--text-base); }
  .steps { margin: 12px 0 24px; }
  .steps span { flex: 1; background: var(--border); height: 4px; border-radius: 4px; }
  .steps .filled { background: var(--accent); }
  h2 { font-size: clamp(22px, 4vw, 28px); line-height: 1.18; letter-spacing: -.025em; margin: 0; }
  p { font-size: var(--text-lg); line-height: 1.5; margin: 12px 0 0; }
  .actions { margin-top: 24px; justify-content: flex-end; flex-wrap: wrap; }
  .actions button { min-height: 42px; }
  @media (max-width: 760px), (max-height: 630px) {
    .guide { align-self: end; max-height: calc(100dvh - 116px); }
  }
</style>
