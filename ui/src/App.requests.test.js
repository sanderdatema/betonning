import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { pathToFileURL } from "node:url";
import { runInNewContext } from "node:vm";
import { compile } from "svelte/compiler";
import { render } from "svelte/server";
import { describe, expect, it, vi } from "vitest";

const source = readFileSync(new URL("./App.svelte", import.meta.url), "utf8");
const section = (start, end) => {
  const from = source.indexOf(start);
  return source.slice(from, source.indexOf(end, from));
};
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
};

function boardContext() {
  const requests = [];
  const context = {
    current: "A", boardRevision: 0, boardDataProject: null, moreOffsets: {}, filters: { q: "" }, showArchived: false,
    SERVER_FILTER_KEYS: ["q"], CLOSED_LIMIT: 25, error: "", loading: false,
    states: [], projectLabels: [], milestones: [], items: [], stateCounts: {},
    boardWindow: () => ({ closedLimit: 25, wantCounts: false }),
    setLabelPalette: vi.fn(),
    api: {
      states: async (project) => [project], labels: async (project) => [project],
      milestones: async (project) => [project],
      items: vi.fn((project, filters) => {
        const request = deferred();
        requests.push({ ...request, project, filters });
        return request.promise;
      }),
    },
  };
  runInNewContext(section("  async function loadBoard()", "  // \"Toon meer\""), context);
  return { context, requests };
}

async function flush() { await new Promise((resolve) => setImmediate(resolve)); }

describe("board request context", () => {
  it("renders no previous project data while switching or after failure", async () => {
    const loadingBranch = section('  {:else if loading && !items.length}', '  {:else if searchScope === "all"}')
      .replace('{:else if loading && !items.length}', '{#if loading && !items.length}');
    const template = `<script>let { loading, items, states, projectLabels, milestones } = $props();</script>
      ${loadingBranch}{:else}
      {#each [...items, ...states, ...projectLabels, ...milestones] as value}<p>{value}</p>{/each}{/if}`;
    const compiled = compile(template, { generate: "server" }).js.code.replace(
      "'svelte/internal/server'", JSON.stringify(pathToFileURL(createRequire(import.meta.url).resolve("svelte/internal/server")).href),
    );
    const component = (await import(`data:text/javascript,${encodeURIComponent(compiled)}`)).default;
    const html = (c) => render(component, { props: c }).body;
    const { context: c, requests } = boardContext();
    const first = c.loadBoard();
    await flush();
    requests[0].resolve(["A item"]);
    await first;
    expect(html(c)).toContain("A item");
    const reload = c.loadBoard();
    await flush();
    expect(html(c)).toContain("A item");
    requests[1].resolve(["A item"]);
    await reload;
    c.current = "B";
    const switching = c.loadBoard();
    await flush();
    expect(html(c)).toContain('aria-busy="true"');
    expect(html(c)).not.toContain("A item");
    requests[2].reject(new Error("unavailable"));
    await switching;
    expect(c.error).toBe("unavailable");
    expect(html(c)).not.toContain("A item");
    expect(html(c)).not.toContain(">A</p>");
    expect(c.states).toEqual([]);
    expect(c.projectLabels).toEqual([]);
    expect(c.milestones).toEqual([]);
    expect(c.stateCounts).toEqual({});
  });
  it.each(["success", "error"])("ignores a stale %s and keeps a same-scope reload", async (outcome) => {
    const { context: c, requests } = boardContext();
    const old = c.loadBoard();
    await flush();
    c.current = "B";
    c.filters.q = "new";
    const current = c.loadBoard();
    await flush();
    expect(requests.map((r) => [r.project, r.filters.q])).toEqual([["A", ""], ["B", "new"]]);
    if (outcome === "success") requests[0].resolve(["old"]);
    else requests[0].reject(new Error("old error"));
    await old;
    expect(c.loading).toBe(true);
    expect(c.error).toBe("");
    expect(c.items).toEqual([]);
    requests[1].resolve(["current"]);
    await current;
    expect(c.items).toEqual(["current"]);
    expect(c.states).toEqual(["B"]);
    expect(c.loading).toBe(false);
    const reload = c.loadBoard();
    await flush();
    requests[2].resolve(["reloaded"]);
    await reload;
    expect(c.items).toEqual(["reloaded"]);
  });
  it("keeps the newer board when the older response arrives last", async () => {
    const { context: c, requests } = boardContext();
    const old = c.loadBoard();
    await flush();
    c.current = "B";
    const current = c.loadBoard();
    await flush();
    requests[1].resolve(["current"]);
    await current;
    requests[0].resolve(["old"]);
    await old;
    expect(c.items).toEqual(["current"]);
    expect(c.loading).toBe(false);
  });
});

function searchContext() {
  const requests = [];
  const c = {
    filters: { q: "old" }, searchScope: "all", searchSeq: 0, searchTimer: null,
    searchResults: [], searching: false, error: "", projects: [],
    setTimeout, clearTimeout, annotateSearchResults: (rows) => rows,
    api: { search: vi.fn((q) => { const r = deferred(); requests.push({ ...r, q }); return r.promise; }) },
    loadBoard: vi.fn(),
  };
  runInNewContext(section("  function onSearchInput(e)", "  // \"Recent gewijzigd\""), c);
  return { c, requests };
}

describe("global search request context", () => {
  it.each(["success", "error"])("ignores a stale %s after a new query or clear", async (outcome) => {
    const { c, requests } = searchContext();
    const old = c.runGlobalSearch();
    c.onSearchInput({ currentTarget: { value: "new" } });
    const current = c.runGlobalSearch();
    clearTimeout(c.searchTimer);
    if (outcome === "success") requests[0].resolve(["old"]);
    else requests[0].reject(new Error("old error"));
    await old;
    expect(c.searching).toBe(true);
    expect(c.error).toBe("");
    expect(c.searchResults).toEqual([]);
    requests[1].resolve(["new"]);
    await current;
    expect(c.searchResults).toEqual(["new"]);
    const pending = c.runGlobalSearch();
    c.onSearchInput({ currentTarget: { value: "" } });
    clearTimeout(c.searchTimer);
    if (outcome === "success") requests[2].resolve(["late"]);
    else requests[2].reject(new Error("late error"));
    await pending;
    expect(c.searchResults).toEqual([]);
    expect(c.searching).toBe(false);
    expect(c.error).toBe("");
  });
  it("keeps the newer search when the older response arrives last", async () => {
    const { c, requests } = searchContext();
    const old = c.runGlobalSearch();
    c.filters.q = "new";
    const current = c.runGlobalSearch();
    requests[1].resolve(["new"]);
    await current;
    requests[0].resolve(["old"]);
    await old;
    expect(c.searchResults).toEqual(["new"]);
    expect(c.searching).toBe(false);
  });
});
