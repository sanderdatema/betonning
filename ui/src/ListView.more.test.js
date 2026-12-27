import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import { render } from "svelte/server";
import { describe, expect, it } from "vitest";
import ListView from "./ListView.svelte";
import { appendColumnPage, boardWindow, buildColumns, filterItems } from "./lib/board.js";
import { setLocale } from "./lib/i18n.js";

const source = readFileSync(new URL("./App.svelte", import.meta.url), "utf8");
const start = source.indexOf("  async function loadBoard()");
const functions = source.slice(start, source.indexOf("  // My Issues", start));

describe("closed history in the list", () => {
  it("loads ticket 26 on request while keeping the initial board window", async () => {
    const fixture = Array.from({ length: 26 }, (_, i) => ({
      ref: `TEST-${i + 1}`, title: `Ticket ${i + 1}`, state: "Done", labels: [],
    }));
    const calls = [];
    const c = {
      current: "TEST", boardRevision: 0, boardDataProject: null, moreOffsets: {},
      filters: { q: "", assignee: "", label: "", workload: "", milestone: "" },
      showArchived: false, SERVER_FILTER_KEYS: ["q", "assignee", "label", "workload", "milestone"],
      CLOSED_LIMIT: 25, error: "", loading: false, states: [], projectLabels: [], milestones: [],
      items: [], stateCounts: {}, colBusy: new Set(), boardWindow, appendColumnPage,
      setLabelPalette: () => {},
      api: {
        states: async () => [{ name: "Done", group: "completed", closed: true }],
        labels: async () => [], milestones: async () => [], stateCounts: async () => ({ Done: 26 }),
        items: async (_project, options) => {
          calls.push(options);
          const bySequence = [fixture[25], ...fixture.slice(0, 25)];
          return options.state ? bySequence.slice(options.offset, options.offset + options.limit) : fixture.slice(0, options.closed_limit);
        },
      },
    };
    runInNewContext(functions, c);
    await c.loadBoard();
    expect(calls[0].closed_limit).toBe(25);
    expect(c.items).toHaveLength(25);
    expect(c.items.some((item) => item.ref === "TEST-26")).toBe(false);
    const columns = () => buildColumns(c.states, c.items, c.stateCounts, c.items).filter((col) => col.hasMore);
    const list = (moreColumns) => render(ListView, { props: {
      items: filterItems(c.items, c.filters), listScope: "all", moreColumns,
      colBusy: c.colBusy, onloadmore: c.loadMoreColumn,
    } }).body;
    setLocale("en");
    expect(list(columns())).toContain("Show more (1)");
    setLocale("nl");
    expect(list(columns())).toContain("Toon meer (1)");
    expect(list(columns())).not.toContain("TEST-26");
    await c.loadMoreColumn("Done");
    expect(calls[1]).toMatchObject({ state: "Done", offset: 0, limit: 50 });
    expect(list(columns())).toContain("TEST-26");
    expect(columns()).toHaveLength(0);
  });
});
