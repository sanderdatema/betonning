<script>
  import { ArrowLeft } from "@lucide/svelte";
  import { t } from "./lib/i18n.js";

  let { title, scope, icon: Icon, onback, actions, children } = $props();
</script>

<header>
  <div class="title-row">
    {#if onback}
      <button type="button" class="icon-btn" title={$t("common.back")} aria-label={$t("common.back")} onclick={onback}>
        <ArrowLeft size={18} />
      </button>
    {/if}
    <div class="title">
      {#if scope}<p>{scope}</p>{/if}
      <h3>{#if Icon}<Icon size={18} />{/if}{title}</h3>
    </div>
    {@render actions?.()}
  </div>
  {@render children?.()}
</header>

<style>
  header {
    position: sticky;
    top: 0;
    z-index: 1;
    display: grid;
    gap: var(--space-3);
    padding: var(--space-3) 2px;
    margin: -2px -2px var(--space-3);
    border-bottom: 1px solid var(--border);
    background: var(--surface);
  }
  .title-row {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: var(--space-2);
  }
  .title { flex: 1; min-width: 0; overflow-wrap: anywhere; }
  p { color: var(--text-secondary); font-size: var(--text-sm); margin: 0; }
  h3 {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    font-size: var(--text-lg);
    font-weight: 600;
    margin: 0;
  }
</style>
