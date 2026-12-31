<script>
  import { tick, untrack } from "svelte";
  import AutoTextarea from "./AutoTextarea.svelte";
  import {
    ArrowRight, BookOpen, Check, ChevronRight, Circle, CircleCheck, CircleDot,
    FileText, Folder, Globe, Inbox, LayoutGrid, List, MessageSquare, ShieldAlert,
    UserRound,
  } from "@lucide/svelte";
  import { t } from "./lib/i18n.js";

  let { step, completed = $bindable(), ticketTitle = $bindable() } = $props();

  let project = $state("");
  let view = $state("board");
  let mine = $state(false);
  let description = $state(untrack(() => $t("practice.description")));
  let assignee = $state("");
  let workClass = $state("");
  let planOpen = $state(false);
  let blockerOpen = $state(false);
  let answered = $state(false);
  let personalView = $state("");
  let visitedInbox = $state(false);
  let knowledgeView = $state("");
  let visitedKnowledge = $state(false);
  let visitedGuardrail = $state(false);
  let settingsView = $state("");
  let visitedPersonal = $state(false);
  let visitedProject = $state(false);
  let createdTicket = $state(null);
  let testPreview = $state(null);

  const canCreate = $derived(ticketTitle.trim() && description.trim() && assignee === "coding-agent");

  function complete(done = true) {
    completed[step] = done;
  }

  function chooseProject(key) {
    project = key;
    complete(key === "website");
  }

  function applyView(nextView, nextMine) {
    view = nextView;
    mine = nextMine;
    complete(view === "list" && mine);
  }

  async function createTicket(event) {
    event.preventDefault();
    if (!canCreate) return;
    complete();
    await tick();
    createdTicket?.focus();
  }

  async function answerQuestion() {
    answered = true;
    await tick();
    testPreview?.focus();
  }

  function selectWorkClass(value) {
    workClass = value;
    complete(value === "standard");
  }

  function openPersonalView(value) {
    personalView = value;
    if (value === "inbox") visitedInbox = true;
    if (value === "my-tickets" && visitedInbox) complete();
  }

  function openKnowledgeView(value) {
    knowledgeView = value;
    if (value === "knowledge") visitedKnowledge = true;
    if (value === "guardrail") visitedGuardrail = true;
    if (visitedKnowledge && visitedGuardrail) complete();
  }

  function openSettings(value) {
    settingsView = value;
    if (value === "personal") visitedPersonal = true;
    if (value === "project") visitedProject = true;
    if (visitedPersonal && visitedProject) complete();
  }
</script>

{#snippet ticket(ref, title, status, owner, Icon)}
  <div class="ticket">
    <Icon size={16} aria-hidden="true" />
    <div class="ticket-text"><span class="ref">{ref}</span> <strong>{title}</strong></div>
    {#if status}<span class="tag">{status}</span>{/if}
    {#if owner}<span class="owner"><UserRound size={14} aria-hidden="true" />{owner}</span>{/if}
  </div>
{/snippet}

<div class="practice">
  {#if step === 0}
    <div class="panel" data-testid="welcome-ticket">
      <div class="bar"><Globe size={16} aria-hidden="true" /> <strong>Website</strong> <span class="ref">WEB</span></div>
      {@render ticket("WEB-12", $t("practice.contactTicket"), null, null, Circle)}
      <div class="workflow">
        <span><Circle size={13} aria-hidden="true" />{$t("practice.todo")}</span>
        <ArrowRight size={14} aria-hidden="true" />
        <span><CircleDot size={13} aria-hidden="true" />{$t("practice.inProgress")}</span>
        <ArrowRight size={14} aria-hidden="true" />
        <span><CircleCheck size={13} aria-hidden="true" />{$t("practice.done")}</span>
      </div>
    </div>
  {:else if step === 1}
    <div class="stack" role="group" aria-label={$t("nav.projectPicker")}>
      <button class="row toggle" type="button" aria-pressed={project === "website"} data-testid="choose-website" onclick={() => chooseProject("website")}>
        <Globe size={16} aria-hidden="true" /> <strong>Website</strong> <span class="ref">WEB</span>
      </button>
      <button class="row toggle" type="button" aria-pressed={project === "handbook"} onclick={() => chooseProject("handbook")}>
        <Folder size={16} aria-hidden="true" /> <strong>{$t("practice.handbook")}</strong> <span class="ref">DOC</span>
      </button>
    </div>
    {#if project}
      <div class="bar destinations">
        <span><LayoutGrid size={15} aria-hidden="true" />{$t("nav.board")}</span>
        <span><BookOpen size={15} aria-hidden="true" />{$t("practice.knowledge")}</span>
        <span><ShieldAlert size={15} aria-hidden="true" />{$t("rules.title")}</span>
      </div>
    {/if}
  {:else if step === 2}
    <div class="toolbar">
      <div class="group" role="group" aria-label={$t("nav.view")}>
        <button class="sm toggle" type="button" aria-pressed={view === "board"} onclick={() => applyView("board", mine)}>
          <LayoutGrid size={14} aria-hidden="true" />{$t("nav.board")}
        </button>
        <button class="sm toggle" type="button" aria-pressed={view === "list"} data-testid="view-list" onclick={() => applyView("list", mine)}>
          <List size={14} aria-hidden="true" />{$t("nav.list")}
        </button>
      </div>
      <label class="filter"><input type="checkbox" checked={mine} data-testid="filter-mine" onchange={(event) => applyView(view, event.currentTarget.checked)} /> {$t("practice.mineOnly")}</label>
    </div>
    <div class:practice-board={view === "board"} class:panel={view === "list"}>
      {#if view === "board"}
        <div class="practice-column"><span>{$t("practice.todo")}</span>{@render ticket("WEB-12", $t("practice.contactTicket"), null, $t("practice.you"), Circle)}</div>
        <div class="practice-column">
          <span>{$t("practice.inProgress")}</span>
          {#if !mine}{@render ticket("WEB-11", $t("practice.footerTicket"), null, "design-agent", CircleDot)}{/if}
        </div>
      {:else}
        {@render ticket("WEB-12", $t("practice.contactTicket"), $t("practice.todo"), $t("practice.you"), Circle)}
        {#if !mine}
          {@render ticket("WEB-11", $t("practice.footerTicket"), $t("practice.inProgress"), "design-agent", CircleDot)}
        {/if}
      {/if}
    </div>
  {:else if step === 3}
    {#if completed[step]}
      <div class="panel" tabindex="-1" bind:this={createdTicket}>
        {@render ticket("WEB-13", ticketTitle, $t("practice.todo"), "coding-agent", Circle)}
        <div class="panel-body stack">
          <p>{description}</p>
          <p class="caption">{$t("ticket.triageKeepsChoice")}</p>
        </div>
      </div>
    {:else}
      <form class="stack" onsubmit={createTicket}>
        <label class="field">{$t("ticket.title")}<input type="text" required bind:value={ticketTitle} /></label>
        <label class="field">{$t("ticket.description")}
          <AutoTextarea class="full" rows="2" required bind:value={description} />
        </label>
        <div class="form-actions">
          <label class="field">{$t("practice.assignTo")}
            <select bind:value={assignee} data-testid="assign-ticket" required>
              <option value="">{$t("practice.unassigned")}</option>
              <option value="coding-agent">coding-agent</option>
            </select>
          </label>
          <button type="submit" class="primary" data-testid="create-ticket" disabled={!canCreate}>{$t("ticket.create")}</button>
        </div>
      </form>
    {/if}
  {:else if step === 4}
    <div class="stack">
      <div class="field">
        <span id="practice-work-class">{$t("detail.workClass")}</span>
        <div class="group" role="group" aria-labelledby="practice-work-class">
          {#each ["routine", "standard", "complex", "veryComplex"] as value (value)}
            <button type="button" class="sm toggle" data-testid={`work-${value}`} aria-pressed={workClass === value} onclick={() => selectWorkClass(value)}>
              {$t(`practice.${value}`)}
            </button>
          {/each}
        </div>
      </div>
      {#if workClass}
        <dl class="facts">
          <div><dt>{$t("practice.modelAdvice")}</dt><dd>{$t("practice.installModel")}</dd></div>
          <div><dt>{$t("practice.effort")}</dt><dd>{$t("practice.medium")}</dd></div>
          <div><dt>{$t("projectSettings.triage")}</dt><dd>{$t("practice.triageSummary")}</dd></div>
        </dl>
      {/if}
    </div>
  {:else if step === 5}
    <div class="panel">
      {@render ticket("WEB-13", ticketTitle, $t("practice.todo"), null, Circle)}
      <div class="panel-body stack">
        <button type="button" class="row" data-testid="open-plan" aria-expanded={planOpen} onclick={() => { planOpen = !planOpen; }}>
          <FileText size={16} aria-hidden="true" /> <strong>{$t("practice.plan")}</strong> <ChevronRight class="end" size={14} aria-hidden="true" />
        </button>
        {#if planOpen}
          <p>{$t("practice.planSummary")}</p>
          <dl class="facts">
            <div><dt>{$t("practice.discussion")}</dt><dd>{$t("practice.discussionNote")}</dd></div>
            <div><dt>{$t("practice.subtask")}</dt><dd><span class="ref">WEB-14</span> {$t("practice.subtaskTitle")}</dd></div>
            <div><dt>{$t("practice.blockedBy")}</dt><dd><button type="button" class="link ref" data-testid="inspect-blocker" aria-expanded={blockerOpen} onclick={() => { blockerOpen = !blockerOpen; if (blockerOpen) complete(); }}>WEB-12</button></dd></div>
          </dl>
          {#if blockerOpen}
            {@render ticket("WEB-12", $t("practice.contactTicket"), $t("practice.todo"), $t("practice.you"), Circle)}
          {/if}
        {/if}
      </div>
    </div>
  {:else if step === 6}
    <div class="panel">
      <div class="bar"><MessageSquare size={15} aria-hidden="true" /> <strong>coding-agent</strong> <span class="ref">WEB-13</span></div>
      <div class="panel-body stack">
        {#if !answered}
          <p>{$t("practice.agentQuestion")}</p>
          <button type="button" data-testid="answer-question" onclick={answerQuestion}>
            {$t("practice.agentAnswer")} <ArrowRight size={14} aria-hidden="true" />
          </button>
        {:else}
          <div class="toolbar" tabindex="-1" bind:this={testPreview}><strong>{$t("practice.testPreview")}</strong><span class="tag">{$t(completed[step] ? "practice.done" : "ticket.humanTestWaiting")}</span></div>
          <p>{$t("practice.testAction")}</p>
          <div class="test-result"><Check size={16} aria-hidden="true" /> {$t("practice.sentMessage")}</div>
          <button type="button" class="primary" data-testid="approve-test" aria-disabled={completed[step]} onclick={() => complete()}>
            <Check size={16} aria-hidden="true" /> {$t(completed[step] ? "practice.testApproved" : "practice.approveTest")}
          </button>
        {/if}
      </div>
    </div>
  {:else if step === 7}
    <div class="stack">
      <div class="group" role="group" aria-label={$t("nav.navigation")}>
        <button type="button" class="sm toggle" aria-pressed={personalView === "inbox"} data-testid="open-inbox" onclick={() => openPersonalView("inbox")}>
          <Inbox size={15} aria-hidden="true" /> {$t("nav.inbox")} <span class="count">1</span>
        </button>
        <button type="button" class="sm toggle" aria-pressed={personalView === "my-tickets"} data-testid="open-my-tickets" onclick={() => openPersonalView("my-tickets")}>
          <UserRound size={15} aria-hidden="true" /> {$t("nav.myTickets")}
        </button>
      </div>
      {#if personalView === "inbox"}
        <div class="panel">
          <p class="note">{$t("practice.inboxSummary")}</p>
          {@render ticket("WEB-13", $t("practice.agentMention"), null, null, MessageSquare)}
        </div>
      {:else if personalView === "my-tickets"}
        <div class="panel">
          <p class="note">{$t("practice.myTicketsSummary")}</p>
          {@render ticket("WEB-12", $t("practice.contactTicket"), $t("practice.todo"), $t("practice.you"), Circle)}
        </div>
      {/if}
    </div>
  {:else if step === 8}
    <div class="stack">
      <button class="row toggle" type="button" aria-pressed={knowledgeView === "knowledge"} data-testid="open-knowledge" onclick={() => openKnowledgeView("knowledge")}>
        <BookOpen size={16} aria-hidden="true" /> <strong>{$t("practice.knowledgeTitle")}</strong> <span class="tag">{$t("practice.knowledge")}</span>
      </button>
      {#if knowledgeView === "knowledge"}<p class="note advice"><strong>{$t("practice.advice")}</strong> {$t("practice.knowledgeNote")}</p>{/if}
      <button class="row toggle" type="button" aria-pressed={knowledgeView === "guardrail"} data-testid="open-guardrail" onclick={() => openKnowledgeView("guardrail")}>
        <ShieldAlert size={16} aria-hidden="true" /> <strong>{$t("practice.guardrailTitle")}</strong> <span class="tag">{$t("rules.rule")}</span>
      </button>
      {#if knowledgeView === "guardrail"}<p class="note rule"><strong>{$t("practice.required")}</strong> {$t("practice.guardrailNote")}</p>{/if}
    </div>
  {:else if step === 9}
    <div class="stack">
      <div class="group" role="group" aria-label={$t("practice.settings")}>
        <button type="button" class="sm toggle" aria-pressed={settingsView === "personal"} data-testid="open-personal-settings" onclick={() => openSettings("personal")}>{$t("practice.personal")}</button>
        <button type="button" class="sm toggle" aria-pressed={settingsView === "project"} data-testid="open-project-settings" onclick={() => openSettings("project")}>{$t("nav.project")}</button>
      </div>
      {#if settingsView === "personal"}
        <div class="panel">
          <div class="bar"><UserRound size={15} aria-hidden="true" /> <strong>{$t("nav.mySettings")}</strong></div>
          <div class="panel-body stack">
            <div class="field"><strong>{$t("preferences.browserNotifications")}</strong><span>{$t("practice.browserBehavior")}</span></div>
            <div class="field"><strong>{$t("settings.profile")}</strong><span>{$t("practice.personalBehavior")}</span></div>
          </div>
        </div>
      {:else if settingsView === "project"}
        <div class="panel">
          <div class="bar"><Globe size={15} aria-hidden="true" /> <strong>Website</strong><span class="ref">WEB</span></div>
          <div class="panel-body stack">
            <div class="field"><strong>{$t("projectSettings.name")}</strong><span>{$t("practice.projectBehavior")}</span></div>
            <button class="sm" type="button" disabled>{$t("projectSettings.saveName")}</button>
          </div>
        </div>
      {/if}
    </div>
  {/if}
</div>

<style>
  .practice { display: grid; gap: var(--space-3); width: min(100%, 520px); margin-inline: auto; font-size: var(--text-md); line-height: 1.4; overflow-wrap: anywhere; }
  .practice :global(svg) { flex-shrink: 0; }
  .practice button { white-space: normal; }
  .panel, .practice-column { background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius-md); min-width: 0; }
  .bar, .workflow, .ticket, .owner, .group, .toolbar, .filter, .test-result, .destinations span { display: flex; align-items: center; gap: var(--space-2); }
  .bar, .workflow, .ticket, .note, .panel-body { padding: var(--space-3) var(--space-4); }
  .bar, .workflow { flex-wrap: wrap; background: var(--surface-2); color: var(--text-secondary); }
  .bar { border-radius: var(--radius-md) var(--radius-md) 0 0; }
  .bar strong, .note strong { color: var(--text); }
  .workflow { border-radius: 0 0 var(--radius-md) var(--radius-md); font-size: var(--text-base); }
  .workflow span { display: inline-flex; gap: var(--space-1); align-items: center; }
  .ticket + .ticket, .note + .ticket, .ticket + .panel-body { border-top: 1px solid var(--border); }
  .ticket { flex-wrap: wrap; }
  .ticket-text { flex: 1 1 12rem; min-width: 0; }
  .ticket-text .ref { margin-right: var(--space-1); }
  .ref { color: var(--text-secondary); font-family: ui-monospace, monospace; font-size: var(--text-base); white-space: nowrap; }
  .tag, .count { background: var(--surface-2); border-radius: var(--radius-sm); color: var(--text-secondary); padding: 2px var(--space-2); font-size: var(--text-sm); }
  .owner, .note, .facts, .caption, .field span { color: var(--text-secondary); font-size: var(--text-base); }
  .stack, .field { display: grid; gap: var(--space-3); min-width: 0; }
  .field { gap: var(--space-1); }
  .field :is(input, select) { width: 100%; }
  .form-actions { display: flex; align-items: end; gap: var(--space-3); flex-wrap: wrap; }
  .form-actions .field { flex: 1 1 9rem; }
  .row { justify-content: flex-start; text-align: left; min-width: 0; }
  .row :is(.ref, .tag, :global(.end)) { margin-left: auto; }
  .destinations { border-radius: var(--radius-md); gap: var(--space-4); }
  .group, .toolbar { flex-wrap: wrap; }
  .toolbar { justify-content: space-between; }
  .filter { min-height: 32px; }
  .filter input { margin: 0; accent-color: var(--accent); }
  .practice-board { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: var(--space-3); }
  .practice-column { padding: var(--space-2); background: var(--surface-2); }
  .practice-column > span { display: block; padding: 0 var(--space-1) var(--space-2); color: var(--text-secondary); font-size: var(--text-base); }
  .practice-column .ticket { background: var(--surface); border-radius: var(--radius-sm); padding: var(--space-2); }
  .practice-column .ticket-text { flex-basis: 100%; }
  .facts { margin: 0; background: var(--surface-2); border-radius: var(--radius-sm); }
  .facts div { display: flex; flex-wrap: wrap; gap: var(--space-1) var(--space-3); padding: var(--space-2) var(--space-3); }
  .facts div + div { border-top: 1px solid var(--border); }
  .facts dt { font-weight: 600; color: var(--text); }
  .facts dd, p { margin: 0; }
  .test-result { padding: var(--space-3); border-radius: var(--radius-sm); background: var(--success-soft); }
  .practice button[aria-disabled="true"] { background: var(--success-soft); color: var(--text); border-color: var(--border); cursor: default; }
  .advice, .rule { border-inline-start: 3px solid var(--border-strong); background: var(--surface-2); }
  .rule { border-color: var(--guardrail-border); }
</style>
