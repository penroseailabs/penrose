import { parseMarkdownIntoBlocks } from "streamdown";

/**
 * What rich text (components/Rich.tsx) draws as more than words, found in what the reply already says: nothing here
 * asks the agent to write anything new.
 *
 * - a phone number becomes a link with `data-phone` (a chip to call, message or copy it);
 * - a reference a label names (an order, a booking, a PNR, a serial) becomes `<data value>` (a tap copies it);
 * - a table's cells say what they hold (a figure, nothing, a sentence) and its row of totals says so, for how a
 *   table is set;
 * - a line saying "Sources:" and the list under it become one row of chips (`nav.sources`);
 * - in a long reply shown again, each top section becomes `section[data-fold]`, which folds to its heading.
 *
 * It runs after the sanitiser, on text the markdown parser has already made safe, and only ever adds elements of its
 * own: it never turns the reply's words into markup.
 */

type Text = { type: "text"; value: string; children?: undefined };
type Element = { type: "element"; tagName: string; properties: Record<string, unknown>; children: Node[] };
type Node = Text | Element | { type: string; children?: Node[]; value?: string };
type Root = { type: "root"; children: Node[] };

const isElement = (node: Node | undefined): node is Element => node?.type === "element";
const isText = (node: Node | undefined): node is Text => node?.type === "text";
const el = (tagName: string, properties: Record<string, unknown>, children: Node[]): Element => ({
  type: "element",
  tagName,
  properties,
  children,
});
const text = (value: string): Text => ({ type: "text", value });

/** The words under a node, as read. */
export function words(node: Node): string {
  if (isText(node)) return node.value;
  return (node.children ?? []).map(words).join("");
}

// ── Phone numbers ───────────────────────────────────────────────────────────────────────────────────────────────

// Written as a phone number is: with its country code (+1 614 555 0142), or grouped the way a country groups them
// (614-555-0142, (614) 555-0142, 1-800-555-0142, 98765 43210). Never inside a longer run of digits or a word.
const BEFORE = String.raw`(?<![\w+#/.,$€£₹-])(?<!\d[ .-])`;
const AFTER = String.raw`(?![\w-])(?![ .-]?\d)`;
const PLUS = String.raw`\+\d{1,3}[ .-]?(?:\(\d{1,4}\)[ .-]?)?\d(?:[ .-]?\d){6,12}`;
const GROUPED = [
  String.raw`(?:1[ .-])?\(\d{3}\) ?\d{3}[ .-]\d{4}`,
  String.raw`(?:1[ .-])?\d{3}[ .-]\d{3}[ .-]\d{4}`,
  String.raw`18\d{2}[ -]\d{3}[ -]\d{4}`,
  String.raw`[6-9]\d{4} \d{5}`,
].join("|");
// A bare run of ten to twelve digits is a phone number only when the words just before it say so.
const BARE = String.raw`\d{10,12}`;
const PHONE = new RegExp(`${BEFORE}(?:(${PLUS})|(${GROUPED})|(${BARE}))${AFTER}`, "g");
const SAYS_PHONE =
  /\b(?:phone|mobile|cell|call(?:ed|ing)?|ring|dial|whatsapp|sms|tel|helpline|hotline)\b[^.!?\n]{0,32}$/i;

// ── References ──────────────────────────────────────────────────────────────────────────────────────────────────

// What a reference is called, then the small words that may stand between the name and the reference itself.
const LABEL =
  /\b(?:(PNR|confirmation|booking|reservation|reference|ref)|order|case|ticket|complaint|request|tracking|invoice|receipt|serial|model|customer|policy|claim|SR|AWB|UTR|transaction|txn)\b(?:[ ,]*(?:no\.?|number|num\.?|id|code|is|was|#|:|-|–|—))*[ ,]*$/i;
// Capitals and digits, in groups joined by hyphens; a leading # is not part of what is copied.
const TOKEN = /(?<![\w.,$€£₹-])(#?)([A-Z0-9]+(?:-[A-Z0-9]+)*)(?![\w-])(?![.,:]\d)/g;
const DATE = /^\d{4}-\d{2}-\d{2}$/;

/** The reference at `match`, when the words before it name one: a run with a digit in it, or the short capitals of a
 *  booking code after a word that promises one. */
function reference(before: string, match: RegExpExecArray): string | null {
  const token = match[2];
  if (token.length < 5 || token.length > 34 || DATE.test(token)) return null;
  const label = LABEL.exec(before);
  if (!label) return null;
  if (/^\d+$/.test(token)) return token.length >= 6 ? token : null; // fewer digits is a count or a price
  if (/\d/.test(token)) return token;
  return label[1] && token.length <= 8 ? token : null;
}

// ── Marking the text ────────────────────────────────────────────────────────────────────────────────────────────

const SKIP = new Set(["a", "code", "pre", "data", "button", "svg", "math"]);
const BLOCK = new Set(["p", "li", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "tr", "table"]);

type Found = { start: number; end: number; node: Element };

/** The phone numbers and references in one run of text, in order, none overlapping. `said` is what was read just
 *  before it in the same paragraph (a label often sits outside the bold that holds the number). */
function marksIn(value: string, said: string): Found[] {
  const found: Found[] = [];
  for (const match of value.matchAll(TOKEN)) {
    const ref = reference(said + value.slice(0, match.index), match as RegExpExecArray);
    if (!ref) continue;
    // The chip shows the reference as written (#4471 with its #); what is copied is the reference alone.
    const start = match.index;
    found.push({ start, end: start + match[0].length, node: el("data", { value: ref }, [text(match[0])]) });
  }
  for (const match of value.matchAll(PHONE)) {
    const [whole, plus, , bare] = match;
    const start = match.index;
    const end = start + whole.length;
    if (found.some((f) => start < f.end && f.start < end)) continue;
    if (bare && !SAYS_PHONE.test(said + value.slice(0, start))) continue;
    const digits = whole.replace(/\D/g, "");
    const number = plus ? `+${digits}` : digits;
    // Only a number written with its country code can be opened in a messaging app from anywhere.
    const properties = { href: `tel:${number}`, dataPhone: number, ...(plus ? { dataIntl: digits } : {}) };
    found.push({ start, end, node: el("a", properties, [text(whole)]) });
  }
  return found.sort((a, b) => a.start - b.start);
}

function markText(parent: Element | Root, said: { value: string }) {
  for (let i = 0; i < parent.children.length; i++) {
    const child = parent.children[i];
    if (isElement(child)) {
      if (SKIP.has(child.tagName)) {
        said.value += words(child);
        continue;
      }
      if (BLOCK.has(child.tagName)) said.value = "";
      markText(child, said);
      continue;
    }
    if (!isText(child)) continue;
    const found = marksIn(child.value, said.value.slice(-80));
    said.value += child.value;
    if (!found.length) continue;
    const parts: Node[] = [];
    let at = 0;
    for (const mark of found) {
      if (mark.start > at) parts.push(text(child.value.slice(at, mark.start)));
      parts.push(mark.node);
      at = mark.end;
    }
    if (at < child.value.length) parts.push(text(child.value.slice(at)));
    parent.children.splice(i, 1, ...parts);
    i += parts.length - 1;
  }
}

// ── Tables ──────────────────────────────────────────────────────────────────────────────────────────────────────

// A figure as a table holds one: 1,240.00, $12.99, ₹2,00,266.59, 42%, 7.8 GB, (310.00), ≈ 917. Not a date, a time, a
// range or a count with its noun ("6 towels"), which read as words.
const FIGURE = /^[≈~]?\s*\(?[+\-−]?\s*(?:[$€£¥₹]|[A-Z]{3}\s)?\s*\d[\d,.\s]*\)?\s*(?:%|[A-Za-z°]{1,3})?$/;
const NOTHING = /^[-–—−]?$/; // a cell left empty, or holding only a dash
const LONG_CELL = 24; // characters from which a cell is a sentence, which wraps, and not a label, which does not

function eachElement(node: Node, visit: (element: Element) => void) {
  if (isElement(node)) visit(node);
  for (const child of node.children ?? []) eachElement(child, visit);
}

/** All of a cell's words are in bold. */
function allBold(cell: Element | undefined) {
  if (!cell) return false;
  const parts = cell.children.filter((child) => !isText(child) || child.value.trim());
  return parts.length > 0 && parts.every((child) => isElement(child) && child.tagName === "strong");
}

/** What a table's cells hold, for how they are set (styles/app.css): a column of figures (`data-num`: lined up on
 *  the right, in digits of one width), a cell with nothing in it (`data-empty`: quiet), a cell that is a sentence
 *  (`data-wrap`: it may wrap; every other cell stays on one line), and the row of totals that closes the table
 *  (`data-total`: its last row, when that alone begins in bold). */
function markTables(tree: Root) {
  eachElement(tree, (table) => {
    if (table.tagName !== "table") return;
    const rows: Element[] = [];
    eachElement(table, (row) => row.tagName === "tr" && rows.push(row));
    const cells = (row: Element) => row.children.filter(isElement);
    const body = rows.filter((row) => cells(row).some((cell) => cell.tagName === "td"));
    const said = body.map((row) => cells(row).map((cell) => words(cell).replace(/\s+/g, " ").trim()));
    const columns = Math.max(0, ...said.map((row) => row.length));
    const figures = Array.from({ length: columns }, (_, i) => {
      const column = said.map((row) => row[i] ?? "").filter((cell) => !NOTHING.test(cell));
      return column.length > 0 && column.every((cell) => FIGURE.test(cell));
    });
    for (const row of rows)
      cells(row).forEach((cell, i) => {
        if (figures[i]) cell.properties.dataNum = "";
      });
    body.forEach((row, r) =>
      cells(row).forEach((cell, i) => {
        if (NOTHING.test(said[r][i])) cell.properties.dataEmpty = "";
        else if (!figures[i] && said[r][i].length > LONG_CELL) cell.properties.dataWrap = "";
      }),
    );
    const last = body.length - 1;
    if (last >= 1 && allBold(cells(body[last])[0]) && !allBold(cells(body[last - 1])[0])) body[last].properties.dataTotal = "";
  });
}

// ── Sources ─────────────────────────────────────────────────────────────────────────────────────────────────────

const SOURCES = /^(?:sources?|references?|citations?)\s*:?$/i;
const SOURCES_LINE =
  /^\s*(?:#{1,6}\s*)?(?:\*\*|__)?\s*(?:sources?|references?|citations?)\s*:?\s*(?:\*\*|__)?\s*:?\s*$/i;
const LIST_START = /^\s*(?:[-*+]|\d+[.)])\s/;

// What stands between a source's name and its link: "YouTube: [..]", "[..] — Reddit", "Reddit (r/x): [..]".
const LEAD_EDGES = /^[\s:;,|·\-–—(]+|[\s:;,|·\-–—)]+$/g;
// What joins one link to the next in a list of them: ", ", "; ", " and ", " · ".
const JOINS = /^(?:[\s,;|·]|and|&)+|(?:[\s,;|·]|and|&)+$/gi;
const PAREN = /^\s*\(([^()]{1,60})\)/;

const flat = (nodes: Node[]) => nodes.map(words).join("").replace(/\s+/g, " ");
const linkOf = (c: Node): c is Element => isElement(c) && c.tagName === "a" && typeof c.properties.href === "string";

/** One list item of sources. An item with one link is one chip, led by the words beside it (the site's name). An item
 *  with several ("YouTube: [a](..), [b](..) (runtime tests). A note.") is a row: its name, a chip per link with the
 *  words in brackets right after it as that chip's note, then what else it said, small, under them. Words alone are
 *  a plain chip. */
function sourceChip(item: Element): Element {
  let content = item.children.filter((c) => !(isText(c) && !c.value.trim()));
  if (content.length === 1 && isElement(content[0]) && content[0].tagName === "p")
    content = content[0].children.filter((c) => !(isText(c) && !c.value.trim()));
  const links = content.filter(linkOf);
  if (links.length === 1) {
    const lead = flat(content.filter((c) => c !== links[0])).replace(LEAD_EDGES, "");
    return el("a", { href: links[0].properties.href, dataSource: "", ...(lead ? { dataLead: lead } : {}) }, links[0].children);
  }
  if (links.length > 1) {
    const first = content.indexOf(links[0]);
    const lead = flat(content.slice(0, first)).replace(LEAD_EDGES, "");
    const chips: Element[] = [];
    const rest: string[] = [];
    links.forEach((link, n) => {
      const end = n + 1 < links.length ? content.indexOf(links[n + 1]) : content.length;
      let after = flat(content.slice(content.indexOf(link) + 1, end));
      const paren = PAREN.exec(after);
      if (paren) after = after.slice(paren[0].length);
      chips.push(el("a", { href: link.properties.href, dataSource: "", ...(paren ? { dataNote: paren[1].trim() } : {}) }, link.children));
      const said = after.replace(JOINS, "").replace(/^[.\s]+/, "").trim();
      if (said) rest.push(said);
    });
    return el("span", { className: ["src-group"] }, [
      ...(lead ? [el("span", { className: ["src-group-lead"] }, [text(lead)])] : []),
      ...chips,
      ...(rest.length ? [el("span", { className: ["src-note"] }, [text(rest.join(" "))])] : []),
    ]);
  }
  return el("span", { className: ["src-chip", "plain"] }, [el("span", { className: ["src-t"] }, content)]);
}

/** "Sources:" (a line or a heading of its own) and the list right under it, as one row of chips. */
function gatherSources(parent: Element | Root) {
  const blocks = parent.children;
  for (let i = 0; i < blocks.length; i++) {
    const label = blocks[i];
    if (!isElement(label) || !/^(?:p|h[1-6])$/.test(label.tagName) || !SOURCES.test(words(label).trim())) continue;
    let j = i + 1;
    while (j < blocks.length && isText(blocks[j]) && !(blocks[j] as Text).value.trim()) j++;
    const list = blocks[j];
    if (!isElement(list) || (list.tagName !== "ul" && list.tagName !== "ol")) continue;
    const items = list.children.filter(isElement).filter((item) => item.tagName === "li");
    // A list with lists inside it is more than a row of sources: it stays a list.
    if (!items.length || items.some((item) => item.children.some((c) => isElement(c) && /^(?:ul|ol)$/.test(c.tagName))))
      continue;
    const name = words(label).trim().replace(/\s*:$/, "");
    const row = el("nav", { className: ["sources"], ariaLabel: name }, [
      el("span", { className: ["sources-label"] }, [text(name)]),
      ...items.map(sourceChip),
    ]);
    blocks.splice(i, j - i + 1, row);
  }
}

// ── Sections that fold ──────────────────────────────────────────────────────────────────────────────────────────

const FOLD_FROM = 2500; // characters: a shorter reply is read in one go
const FOLD_SECTIONS = 3;

/** The heading level a reply's sections fold at: the highest level it has at least three headings of, when the reply
 *  is long. 0 when it does not fold. */
export function foldLevel(markdown: string): number {
  if (markdown.length < FOLD_FROM) return 0;
  const counts = [0, 0, 0, 0, 0, 0, 0];
  let fence = "";
  for (const line of markdown.split("\n")) {
    const mark = /^ {0,3}(`{3,}|~{3,})/.exec(line)?.[1];
    if (mark) fence = !fence ? mark[0] : mark[0] === fence ? "" : fence;
    else if (!fence) {
      const depth = /^ {0,3}(#{1,6})\s+\S/.exec(line)?.[1].length;
      if (depth) counts[depth]++;
    }
  }
  const level = counts.findIndex((n, depth) => depth > 0 && n >= FOLD_SECTIONS);
  return level > 0 ? level : 0;
}

const headingDepth = (block: string) => /^\s*(#{1,6})\s+\S/.exec(block)?.[1].length ?? 0;

/** The first sentence of a section's first paragraph: what its folded heading says it holds. */
function summaryOf(section: Node[]): string {
  const first = section.find((node) => isElement(node) && node.tagName === "p");
  const said = first ? words(first).replace(/\s+/g, " ").trim() : "";
  const sentence = /^.*?[.!?](?=\s|$)/.exec(said)?.[0] ?? said;
  return sentence.length > 160 ? `${sentence.slice(0, 157).trimEnd()}…` : sentence;
}

/** A block that opens with a heading of the fold's level becomes a section: the heading, then its body. */
function foldSection(tree: Root, level: number) {
  const at = tree.children.findIndex(isElement);
  const heading = tree.children[at];
  if (!isElement(heading) || heading.tagName !== `h${level}`) return;
  const body = tree.children.slice(at + 1);
  if (!body.some(isElement)) return;
  tree.children = [
    el("section", { dataFold: "", dataSummary: summaryOf(body) }, [
      heading,
      el("div", { className: ["fold-body"] }, body),
    ]),
  ];
}

// ── The plugin, and how a reply is cut into blocks for it ───────────────────────────────────────────────────────

/** The rehype plugin. `fold` is the heading level whose sections fold (0: none). */
export function rehypeMarks({ fold = 0 }: { fold?: number } = {}) {
  return (tree: Root) => {
    markTables(tree);
    markText(tree, { value: "" });
    gatherSources(tree);
    if (fold) foldSection(tree, fold);
  };
}

// A block of plain words: not a list, a table, a heading, a code fence, a quote or a picture.
const plainWords = (block: string) => !/^\s*(?:[-*+]\s|\d+[.)]\s|\||#{1,6}\s|```|~~~|>|!\[)/.test(block);

/** Streamdown draws a reply block by block, each parsed on its own. Two things above span blocks, so those blocks
 *  are joined before they are drawn: "Sources:" with its list, and (when the reply folds) a heading of the fold's
 *  level with all that follows it up to the next heading of that level or above. A reply with neither is cut exactly
 *  as Streamdown cuts it. */
function blocksOf(markdown: string, fold: number): string[] {
  const blocks = parseMarkdownIntoBlocks(markdown);
  const join = (parts: string[]) =>
    parts
      .filter((part) => part.trim())
      .map((part) => part.trimEnd())
      .join("\n\n");

  let joined = false;
  const withSources: string[] = [];
  for (let i = 0; i < blocks.length; i++) {
    if (SOURCES_LINE.test(blocks[i])) {
      let j = i + 1;
      while (j < blocks.length && !blocks[j].trim()) j++;
      if (j < blocks.length && LIST_START.test(blocks[j])) {
        withSources.push(join(blocks.slice(i, j + 1)));
        joined = true;
        i = j;
        continue;
      }
    }
    withSources.push(blocks[i]);
  }
  if (!fold) return joined ? withSources : blocks;

  const out: string[] = [];
  let section: string[] | null = null;
  const close = (last = false) => {
    if (!section) return;
    let keep = section.length;
    if (last) {
      // The reply's closing words (what is still uncertain, what it offers next) come after its last section and
      // must not fold away with it: the section ends at its last list or table, or after its first block when it
      // is all plain words.
      let solid = -1;
      for (let k = section.length - 1; k >= 1 && solid < 0; k--)
        if (section[k].trim() && !plainWords(section[k])) solid = k;
      const first = section.findIndex((block, k) => k >= 1 && !!block.trim());
      keep = (solid > 0 ? solid : first > 0 ? first : section.length - 1) + 1;
    }
    out.push(join(section.slice(0, keep)), ...section.slice(keep));
    section = null;
  };
  for (const block of withSources) {
    const depth = headingDepth(block);
    if (depth && depth <= fold) {
      close();
      if (depth === fold) section = [block];
      else out.push(block);
    } else if (section) section.push(block);
    else out.push(block);
  }
  close(true);
  return out;
}

// One function per fold level, so Streamdown is always handed the same one.
const splitters = new Map<number, (markdown: string) => string[]>();
export function splitter(fold: number) {
  let split = splitters.get(fold);
  if (!split) splitters.set(fold, (split = (markdown) => blocksOf(markdown, fold)));
  return split;
}
