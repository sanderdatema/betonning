<script>
  import { t } from "./lib/i18n.js";

  let { step = $bindable(0), actions, onfinish } = $props();
  const steps = ["board", "ticket", "inbox"];
  const current = $derived(steps[step]);
  let saving = $state(false);
  let failed = $state(false);

  async function finish() {
    saving = true;
    failed = false;
    try {
      await onfinish();
    } catch {
      failed = true;
    } finally {
      saving = false;
    }
  }
</script>

<section class="tour" aria-label={$t("tour.title")}>
  <div class="tour-copy" aria-live="polite">
    <div class="tour-label">{$t("tour.title")} <span aria-hidden="true">{step + 1} / {steps.length}</span></div>
    <h2>{$t(`tour.${current}.title`)}</h2>
    <p>{$t(`tour.${current}.body`)}</p>
  </div>
  <div class="tour-actions">
    <button class="ghost" disabled={saving} onclick={finish}>{$t("tour.skip")}</button>
    {#if step > 0}
      <button class="ghost" disabled={saving} onclick={() => step -= 1}>{$t("tour.back")}</button>
    {/if}
    {#if actions[current]}
      <button class="ghost" disabled={saving} onclick={actions[current]}>{$t(`tour.${current}.action`)}</button>
    {/if}
    {#if step < steps.length - 1}
      <button class="primary" disabled={saving} onclick={() => step += 1}>{$t("tour.next")}</button>
    {:else}
      <button class="primary" disabled={saving} onclick={finish}>{$t("tour.finish")}</button>
    {/if}
  </div>
  {#if failed}<p class="error" role="alert">{$t("tour.saveError")}</p>{/if}
</section>

<style>
  .tour {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: .65rem 1.25rem;
    padding: .8rem 1.25rem;
    border-block: 1px solid var(--accent);
    border-inline-start: 4px solid var(--accent);
    background: var(--accent-soft);
  }
  .tour-copy { flex: 1 1 20rem; }
  .tour-label { display: flex; align-items: center; gap: .5rem; margin-bottom: .3rem; color: var(--text); font-size: var(--text-sm); font-weight: 700; }
  .tour-label span { padding: .1rem .4rem; border: 1px solid var(--accent); border-radius: 999px; background: var(--surface); }
  h2 { margin: 0 0 .25rem; font-size: var(--text-md); }
  p { margin: 0; color: var(--text-secondary); font-size: var(--text-sm); }
  .tour-actions { display: flex; flex-wrap: wrap; gap: .35rem; }
  p.error { flex: 1 0 100%; }
</style>
