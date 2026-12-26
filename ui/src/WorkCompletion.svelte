<script>
  import { t } from "./lib/i18n.js";
  import { renderMarkdown } from "./lib/markdown.js";

  let { value, humanTestPending = false, knownHandles = [], projectKeys = [] } = $props();
</script>

{#if value}
  <section aria-label={$t("completion.title")}>
    <strong>{$t("completion.title")}</strong>
    <div class="md">{@html renderMarkdown(value.result_md, knownHandles, projectKeys)}</div>
    {#if humanTestPending}
      <p role="status">{$t("ticket.humanTestWaiting")}</p>
    {/if}
    <details>
      <summary>{$t("completion.details")}</summary>
      {#if value.files.length}
        <p><strong>{$t("completion.files")}</strong></p>
        <ul>
          {#each value.files as file}
            <li><code>{file}</code></li>
          {/each}
        </ul>
      {/if}
      <p><strong>{$t("completion.checks")}</strong></p>
      <ul>
        {#each value.checks as check}
          <li>
            <strong>{$t(`completion.${check.outcome}`)}</strong> · {check.name}
            {#if check.detail}<div>{check.detail}</div>{/if}
            {#if check.skip_reason}<div>{$t("completion.skipReason", {reason: check.skip_reason})}</div>{/if}
            {#if check.criterion}<div>{$t("completion.criterion", {criterion: check.criterion})}</div>{/if}
          </li>
        {/each}
      </ul>
      {#if value.handover_md}
        <p><strong>{$t("completion.testSteps")}</strong></p>
        <p>{value.handover_md}</p>
      {/if}
    </details>
  </section>
{/if}

<style>
  section {
    margin-bottom: var(--space-4);
    padding: var(--space-3);
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    overflow-wrap: anywhere;
  }
  p, details { margin: var(--space-2) 0; }
  summary { cursor: pointer; }
  ul { padding-inline-start: var(--space-5); list-style: disc; }
</style>
