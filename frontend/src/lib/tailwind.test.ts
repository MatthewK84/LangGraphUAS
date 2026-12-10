import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";

import tailwind from "@tailwindcss/postcss";
import postcss from "postcss";
import { describe, expect, it } from "vitest";

describe("Tailwind stylesheet", () => {
  it("generates token utilities, component styles, and the wide breakpoint", async () => {
    const from = fileURLToPath(new URL("../app/globals.css", import.meta.url));
    const css = await readFile(from, "utf8");
    const result = await postcss([tailwind()]).process(css, { from });
    const rules = new Map<string, string>();
    result.root.walkRules((rule) => {
      rules.set(rule.selector, rule.toString());
    });

    expect(rules.get(".bg-app")).toContain("background-color: var(--bg-app)");
    expect(rules.get(".text-fg")).toContain("color: var(--text-primary)");
    expect(rules.get(".h-header")).toContain("height: var(--panel-header-h)");
    expect(rules.get(".min-w-shell")).toContain(
      "min-width: var(--shell-min-w)",
    );
    expect(rules.get(".section-label")).toContain("color: var(--text-muted)");
    expect(result.css).toMatch(/@media\s*\(width\s*>=\s*1900px\)/);
    expect(rules.get(".wide\\:grid-cols-2")).toContain(
      "grid-template-columns: repeat(2, minmax(0, 1fr))",
    );
  });
});
