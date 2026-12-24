<script>
  import { t } from "./lib/i18n.js";
  import { ChevronRight } from "@lucide/svelte";

  let { rule, onopen, preview = false } = $props();
  const matches = $derived(rule.matching_tasks ?? { count: 0, tasks: [] });
</script>

<section class="rule-tasks" aria-label={$t("rules.tasks")}>
  <h3>{$t("rules.tasks")} <span>{matches.count}</span></h3>
  {#each matches.tasks as task (task.ref)}
    <button class="task-link" onclick={() => onopen(task.ref)}>
      <span>{task.ref}</span>
      <strong>{task.title}</strong>
      <ChevronRight size={14} />
    </button>
  {:else}
    <p class="muted">{$t("rules.noTasks")}</p>
  {/each}
  {#if preview && matches.count > matches.tasks.length}
    <button class="link more" onclick={() => onopen(rule.ref)}>
      {$t("rules.allTasks", { count: matches.count })}
    </button>
  {/if}
</section>

<style>
  .rule-tasks { min-width: 0; }
  h3 { display: flex; align-items: center; gap: 8px; font-size: 15px; font-weight: 600; margin-bottom: 8px; }
  h3 span { font-size: 13px; font-variant-numeric: tabular-nums; color: var(--text-secondary); }
  button.task-link {
    display: grid; grid-template-columns: auto minmax(0, 1fr) auto; gap: 10px;
    align-items: baseline; text-align: left; width: 100%; padding: 10px 0;
    background: transparent; border: 0; border-top: 1px solid var(--border);
    border-radius: 0; white-space: normal; color: var(--text-secondary);
  }
  .task-link span { font-size: 12px; font-weight: 600; color: var(--accent); }
  .task-link strong { font-size: 14px; line-height: 1.4; font-weight: 450; color: var(--text); overflow-wrap: anywhere; }
  .task-link:hover strong { color: var(--accent); text-decoration: underline; }
  .task-link :global(svg) { align-self: center; }
  .more { margin-top: 8px; }
</style>
