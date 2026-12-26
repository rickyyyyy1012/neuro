import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { inline, Markdown, parseBlocks } from "./markdown";

const line = (text: string) => renderToStaticMarkup(createElement("p", null, ...inline(text))).slice(3, -4);
const page = (text: string) => renderToStaticMarkup(createElement(Markdown, { text }));

describe("blocks", () => {
  it("keeps line breaks and splits at empty lines", () => {
    expect(parseBlocks("a\nb\r\n\n\nc")).toEqual([{ kind: "text", text: "a\nb" }, { kind: "text", text: "c" }]);
  });

  it("takes code as it is, also without an end", () => {
    expect(parseBlocks("see\n```python\n  a = 1\n\n- b\n```\nafter")).toEqual([
      { kind: "text", text: "see" }, { kind: "code", text: "  a = 1\n\n- b" }, { kind: "text", text: "after" },
    ]);
    expect(parseBlocks("````\n```\n**x**")).toEqual([{ kind: "code", text: "```\n**x**" }]);
    expect(parseBlocks("```one line```")).toEqual([{ kind: "text", text: "```one line```" }]);
  });

  it("takes code under a list item, without what only moved it there", () => {
    expect(parseBlocks("1. run\n    ```\n    a\n\n      b\n    ```\n2. done").slice(1)).toEqual([
      { kind: "code", text: "a\n\n  b" }, { kind: "list", items: [{ mark: "2.", level: 0, text: "done" }] },
    ]);
    expect(parseBlocks("a\n\n    ```\n    b")).toHaveLength(2); // without a list it is no code
  });

  it("reads lists with levels, numbers and lines that go on", () => {
    const item = (mark: string, level: number, text: string) => ({ mark, level, text });
    expect(parseBlocks("Do:\n1. one\n   more\n   - sub\n2) two\n\n* three\nend")).toEqual([
      { kind: "text", text: "Do:" },
      { kind: "list", items: [item("1.", 0, "one\nmore"), item("•", 1, "sub"), item("2)", 0, "two"), item("•", 0, "three")] },
      { kind: "text", text: "end" },
    ]);
    expect(parseBlocks("*waves* hi\n-5 degrees")[0].kind).toBe("text");
  });
});

describe("inline", () => {
  it.each([
    ["**bold** and *italic* and _this_", "<strong>bold</strong> and <em>italic</em> and <em>this</em>"],
    ["***both***", "<strong><em>both</em></strong>"],
    ["*a **b** c*", "<em>a <strong>b</strong> c</em>"],
    ["`a*b*` ``c`d``", "<code>a*b*</code> <code>c`d</code>"],
    ["`` ` `` ` a ` `  `", "<code>`</code> <code>a</code> <code>  </code>"],
    ["*sighs* (*quietly*), \u{1F600}*waves*", "<em>sighs</em> (<em>quietly</em>), \u{1F600}<em>waves</em>"],
    ["[laugh] ok [sigh]", '<span class="cue">[laugh]</span> ok <span class="cue">[sigh]</span>'],
  ])("%s", (text, html) => expect(line(text)).toBe(html));

  it.each(["2*3*4", "2 * 3 * 4", "snake_case_name", "¯\\_(ツ)_/¯", "**open", "a ` b", "* * *", "[image]", "_", "****"])(
    "leaves %s alone", (text) => expect(line(text)).toBe(text));

  const link = (address: string, text = address) => `<a href="${address}" target="_blank" rel="noreferrer">${text}</a>`;

  it("makes links of web addresses, and shows where one with a text goes", () => {
    expect(line("[docs](https://a.b/c_d_e)")).toBe(`<span>${link("https://a.b/c_d_e", "docs")} <span class="address">(https://a.b/c_d_e)</span></span>`);
    expect(line("[https://a.b](https://a.b)")).toBe(link("https://a.b"));
    expect(line("see https://a.b/_c_/d_e_ or http://c.d")).toBe(`see ${link("https://a.b/_c_/d_e_")} or ${link("http://c.d")}`);
    expect(line("**https://a.b/c**")).toBe(`<strong>${link("https://a.b/c")}</strong>`);
  });

  it.each([
    ["https://a.b/c.", "https://a.b/c", "."], ["(https://a.b)", "https://a.b", ")"], ["https://a.b/c_(d), so", "https://a.b/c_(d)", ", so"],
    ["https://a.b/?x=1&y=2!?", "https://a.b/?x=1&amp;y=2", "!?"], ["“https://a.b”", "https://a.b", "”"],
  ])("leaves the end of the sentence out of %s", (text, address, rest) => {
    expect(line(text).replace(/^[(“]/, "")).toBe(link(address) + rest);
  });

  it.each(["[x](javascript:alert(1))", "javascript:alert(1)", "file:///C:/a", "[x](file:///C:/a)", "ms-settings:", "https://", "https:// a", "mailto:a@b.c", "www.a.b"])(
    "makes no link of %s", (text) => {
      expect(line(text)).toBe(text);
      expect(page(text)).not.toContain("<a");
    });
});

it("never lets HTML through", () => {
  const html = page("<img src=x onerror=alert(1)>\n\n- <b>x</b>\n\n```\n<script>\n```\n`<i>` **<u>**");
  expect(html).not.toMatch(/<(img|b|script|i|u)[ >]/);
  expect(html).toContain("&lt;img src=x");
});

it.each([
  "*a ", "**a ", "_a ", "`a", "`", "*", "**a*b_c`d ", "[a](", "[", "[laugh]", "```\n", "- a\n", " ", "- ", "\n", "https://", "https://a.b ", "https://a.b)", "http://a.b/(", "(*", "*a* ", "`` ` ",
])("is quick with 20,000 characters of %j", (piece) => {
  const text = piece.repeat(Math.ceil(20_000 / piece.length));
  const start = performance.now();
  page(text);
  expect(performance.now() - start).toBeLessThan(500);
});
