import { render } from "svelte/server";
import { afterEach, describe, expect, it } from "vitest";
import { setLocale } from "./lib/i18n.js";
import WorkCompletion from "./WorkCompletion.svelte";

afterEach(() => setLocale("en"));

describe("work completion summary", () => {
  const value = {
    result_md: "**Keyboard navigation** added.",
    files: ["ui/navigation.js"],
    checks: [
      { name: "Keyboard test", outcome: "passed", criterion: "Press Enter" },
      { name: "Browser test", outcome: "skipped", skip_reason: "No browser needed" },
    ],
    handover_md: "Tab to the new control.",
  };

  it.each([
    ["en", "Work summary", "Show verification details", "Skipped"],
    ["nl", "Samenvatting van het werk", "Toon controledetails", "Overgeslagen"],
  ])("renders localized summaries and collapsed evidence in %s", (locale, title, details, skipped) => {
    setLocale(locale);
    const { body } = render(WorkCompletion, { props: { value, humanTestPending: true } });
    expect(body).toContain(title);
    expect(body).toContain("<strong>Keyboard navigation</strong>");
    expect(body).toContain('role="status"');
    expect(body).toMatch(new RegExp(`<summary[^>]*>${details}</summary>`));
    expect(body).toMatch(/<details[^>]*>/);
    expect(body).not.toMatch(/<details[^>]*\sopen\b/);
    expect(body).toContain(skipped);
    expect(body).toContain("ui/navigation.js");
    expect(body).toContain("Press Enter");
    expect(body).toContain("No browser needed");
  });

  it("omits the section before completion and clears the pending label after approval", () => {
    expect(render(WorkCompletion).body).not.toContain("<section");
    expect(render(WorkCompletion, { props: { value } }).body).not.toContain('role="status"');
  });
});
