/**
 * A2UI surfaces in a reply (a trial, branch a2ui; backend setting `reply_surfaces`). The orchestrator writes a
 * surface in A2UI Express between `<a2ui>` and `</a2ui>`, in the middle of its markdown
 * (backend/agent_prompts/shared/surfaces.md). To the markdown parser those tags are raw HTML, which a reply never
 * renders, so before the text is parsed each block becomes a code fence tagged `a2ui`: rich text then hands its
 * source to components/Surface.tsx, the way a `mermaid` fence becomes a diagram.
 */
export const SURFACE_LANGUAGE = "a2ui";

const OPEN = "<a2ui>";
const CLOSE = "</a2ui>";
// Four tildes: Express source has no reason to hold a line of them, and backticks stay free for its strings.
const FENCE = "~~~~";
// A code fence or backticks a model put around the tags themselves: `\`\`\`a2ui` before the opening one, `\`\`\``
// after the closing one.
const WRAP_BEFORE = /(?:^|\n)[ \t]*`{1,}[\w-]*[ \t]*\n?[ \t]*$/;
const WRAP_AFTER = /^[ \t]*\n?[ \t]*`{1,}[ \t]*(?=\n|$)/;

/**
 * `markdown` with every surface block as a fence tagged `a2ui`. A block still being written (`streaming`) is a
 * fence left open, which rich text shows as one being drawn; the first characters of an opening tag at the very end
 * of a text still streaming are held back, so `<a2` never flashes by as words.
 */
export function surfaceFences(markdown: string, streaming: boolean): string {
  if (!markdown.includes("<")) return markdown;
  let out = "";
  let at = 0;
  for (;;) {
    const open = markdown.indexOf(OPEN, at);
    if (open < 0) break;
    out += markdown.slice(at, open).replace(WRAP_BEFORE, "");
    const from = open + OPEN.length;
    const close = markdown.indexOf(CLOSE, from);
    const source = markdown.slice(from, close < 0 ? undefined : close).replace(/^[ \t]*\n/, "");
    out += `\n\n${FENCE}${SURFACE_LANGUAGE}\n${source}`;
    if (close < 0) return out;
    out += `${source.endsWith("\n") ? "" : "\n"}${FENCE}\n\n`;
    at = close + CLOSE.length;
    at += WRAP_AFTER.exec(markdown.slice(at))?.[0].length ?? 0;
  }
  let rest = markdown.slice(at);
  if (streaming)
    for (let n = Math.min(OPEN.length - 1, rest.length); n > 0; n--)
      if (rest.endsWith(OPEN.slice(0, n))) {
        rest = rest.slice(0, -n);
        break;
      }
  return out + rest;
}
