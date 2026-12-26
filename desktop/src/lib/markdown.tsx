/**
 * Neuro's replies as React elements: paragraphs, lists, code, bold, italics and links. No HTML. A link is http or https and asks for
 * a new window, which Rust turns into a tab of the browser (`on_new_window`): followed here, it would replace the app. Its address is
 * always shown, because the text of a link can say anything. What is not closed stays as it was typed. Each marker is searched once,
 * so odd input is not slow.
 */
import { memo, type ReactNode, useEffect, useState } from "react";

import { useToast } from "./toast";

const COPIED_MS = 1500;

type Block =
  | { kind: "text"; text: string }
  | { kind: "code"; text: string }
  | { kind: "list"; items: Item[] };

interface Item {
  mark: string;
  level: number;
  text: string;
}

const FENCE = /^(\s*)(`{3,}|~{3,})[^`]*$/;
const ITEM = /^(\s*)([-*+•]|\d{1,9}[.)])\s+(\S.*)$/;

export function parseBlocks(source: string): Block[] {
  const blocks: Block[] = [];
  let text: string[] = [];
  let indents: number[] = []; // of the open list's levels
  const flush = () => {
    if (text.length) blocks.push({ kind: "text", text: text.join("\n") });
    text = [];
  };

  const lines = source.replace(/\r\n?/g, "\n").split("\n");
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const last = text.length ? undefined : blocks.at(-1);
    const [, margin = "", mark] = FENCE.exec(line) ?? [];
    const fence = margin.length <= 3 || last?.kind === "list" ? mark : undefined; // under a list item it is as far in as its text
    const item = fence ? null : ITEM.exec(line);
    if (fence) {
      flush();
      const code: string[] = [];
      while (++i < lines.length && !closes(lines[i], fence)) code.push(withoutMargin(lines[i], margin.length));
      blocks.push({ kind: "code", text: code.join("\n") });
    } else if (item) {
      const [, indent, mark, content] = item;
      let list = last;
      if (list?.kind !== "list") {
        flush();
        list = { kind: "list", items: [] };
        blocks.push(list);
        indents = [];
      }
      while (indents.length && indents[indents.length - 1] >= indent.length) indents.pop();
      indents.push(indent.length);
      list.items.push({ mark: /\d/.test(mark) ? mark : "•", level: Math.min(indents.length - 1, 4), text: content });
    } else if (!line.trim()) {
      flush();
    } else if (last?.kind === "list" && /^\s/.test(line) && lines[i - 1].trim()) {
      last.items[last.items.length - 1].text += `\n${line.trim()}`;
    } else {
      text.push(line);
    }
  }
  flush();
  return blocks;
}

/** Without the spaces that only put the code under its list item. */
const withoutMargin = (line: string, width: number) => line.slice(Math.min(width, line.length - line.trimStart().length));

function closes(line: string, fence: string): boolean {
  const mark = line.trim();
  return mark.length >= fence.length && mark === fence[0].repeat(mark.length);
}

// ----------------------------------------------------------------- inline

/** What may begin something. A web address is taken whole, for the underscores in it. */
const START = /`+|\*\*|[*_]|\[(?:laugh|sigh|gasp|whispers)\]|\[([^[\]\n]{1,300})\]\((https?:\/\/[^\s()]{1,2000})\)|https?:\/\/[^\s*]+/g;
const WORD = /[\p{L}\p{N}]/u;

/** `around`: the markers that it is inside of. None is opened again in itself, so this does not go deep. */
export function inline(text: string, around: string[] = []): ReactNode[] {
  const parts: ReactNode[] = [];
  const literal = new Set(around); // markers that begin nothing (any more)
  let done = 0;
  const add = (from: number, to: number, part: ReactNode) => {
    if (from > done) parts.push(text.slice(done, from));
    parts.push(part);
    done = to;
  };

  const start = new RegExp(START);
  for (let match = start.exec(text); match; match = start.exec(text)) {
    const { 0: mark, index: at } = match;
    const inner = at + mark.length;
    const key = parts.length;
    if (match[2]) {
      const [, label, address] = match;
      add(at, inner, label === address ? <Link key={key} to={address} />
        : <span key={key}><Link to={address}>{label}</Link> <span className="address">({address})</span></span>);
      continue;
    }
    if (mark[0] === "h") {
      const address = withoutEnd(mark);
      if (isAddress(address)) add(at, at + address.length, <Link key={key} to={address} />);
      continue;
    }
    if (mark[0] === "[") {
      add(at, inner, <span key={key} className="cue">{mark}</span>);
      continue;
    }
    if (literal.has(mark) || !opens(text, mark, at)) continue;
    const end = closing(text, mark, inner);
    if (end === -1) {
      literal.add(mark);
      continue;
    }
    const content = text.slice(inner, end);
    if (mark[0] === "`") add(at, end + mark.length, <code key={key}>{unpadded(content)}</code>);
    else if (mark === "**") add(at, end + mark.length, <strong key={key}>{inline(content, [...around, mark])}</strong>);
    else add(at, end + mark.length, <em key={key}>{inline(content, [...around, mark])}</em>);
    start.lastIndex = done;
  }
  if (done < text.length) parts.push(text.slice(done));
  return parts;
}

/** The comma, full stop or bracket after a web address belongs to the sentence, unless the bracket was opened in the address. */
function withoutEnd(address: string): string {
  let end = address.length;
  let open = 0; // more ")" than "("
  for (const letter of address) open += letter === ")" ? 1 : letter === "(" ? -1 : 0;
  for (; end > 0; end--) {
    const last = address[end - 1];
    if (last === ")" && open > 0) open--;
    else if (!".,;:!?'\"”’…]>".includes(last)) break;
  }
  return address.slice(0, end);
}

function isAddress(text: string): boolean {
  if (!/^https?:\/\/[^\s/]/.test(text) || text.length > 2000) return false;
  try {
    return ["http:", "https:"].includes(new URL(text).protocol);
  } catch {
    return false;
  }
}

function Link({ to, children = to }: { to: string; children?: ReactNode }) {
  return isAddress(to) ? <a href={to} target="_blank" rel="noreferrer">{children}</a> : children;
}

/** "`` ` ``" is a backtick: one space at each end belongs to the markers. */
const unpadded = (code: string) => (code.startsWith(" ") && code.endsWith(" ") && code.trim() ? code.slice(1, -1) : code);

function opens(text: string, mark: string, at: number): boolean {
  if (mark[0] === "`") return true;
  const [before, after] = [text[at - 1] ?? " ", text[at + mark.length] ?? " "];
  if (/\s/.test(after)) return false;
  return mark === "**" || !(WORD.test(before) || before === "\\" || after === mark); // not 2*3, snake_case or ¯\_(ツ)_/¯
}

/** Where the marker is closed, or -1. Whether a place closes does not depend on where it was opened. */
function closing(text: string, mark: string, from: number): number {
  for (let at = text.indexOf(mark, from); at !== -1; at = text.indexOf(mark, at + 1)) {
    const [before, after] = [text[at - 1], text[at + mark.length] ?? " "];
    if (mark[0] === "`") {
      if (before !== "`" && after !== "`") return at;
    } else if (at > from && !/\s/.test(before) && after !== mark[0] && (mark === "**" || !(before === mark || WORD.test(after)))) {
      return at;
    }
  }
  return -1;
}

// ------------------------------------------------------------- components

export const Markdown = memo(function Markdown({ text }: { text: string }) {
  return (
    <div className="markdown">
      {parseBlocks(text).map((block, i) => {
        if (block.kind === "text") return <p key={i}>{inline(block.text)}</p>;
        if (block.kind === "code") {
          return (
            <div key={i} className="code">
              <pre><code>{block.text}</code></pre>
              <CopyButton text={block.text} label="Copy code" />
            </div>
          );
        }
        return (
          <ul key={i}>
            {block.items.map((item, n) => (
              <li key={n} style={{ "--level": item.level } as React.CSSProperties}>
                <span className="mark">{item.mark}</span>
                <span>{inline(item.text)}</span>
              </li>
            ))}
          </ul>
        );
      })}
    </div>
  );
});

export function CopyButton({ text, label }: { text: string; label: string }) {
  const toast = useToast();
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const timer = window.setTimeout(() => setCopied(false), COPIED_MS);
    return () => window.clearTimeout(timer);
  }, [copied]);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
    } catch {
      toast("Could not copy to the clipboard.", { bad: true });
    }
  };
  return <button type="button" className="copy" onClick={copy} aria-label={copied ? "Copied" : label}>{copied ? "Copied" : "Copy"}</button>;
}
