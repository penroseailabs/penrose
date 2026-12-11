// Writes backend/agent_prompts/shared/surfaces_express.md: how to write A2UI Express for the components a reply's
// surface may use (src/lib/surfaceCatalog.ts), as @a2ui/agent words it. Run after a change to that catalog or an
// update of the @a2ui packages:
//
//   node --experimental-strip-types scripts/a2ui-prompt.mjs
//
// The text is the SDK's own, from its grammar rules to its catalog guidelines. Its opening ("you must output the user
// interface...") and its examples are left out: when to write a surface, and examples with this app's components,
// are in shared/surfaces.md, written by hand.
import { writeFileSync } from "node:fs";
import { A2uiGenerator, CatalogConfig, ExpressFormatFactory } from "@a2ui/agent";
import { surfaceCatalog } from "../src/lib/surfaceCatalog.ts";

const generator = new A2uiGenerator([new CatalogConfig(surfaceCatalog)], undefined, new ExpressFormatFactory());
const snippet = generator.createProcessor({ "1.0": { supportedCatalogIds: [surfaceCatalog.id] } }).promptSnippet;

const from = snippet.indexOf("## Grammar Rules");
const to = snippet.indexOf("## Examples");
if (from < 0 || to < from) throw new Error("The SDK's prompt has changed shape: read it and update this script.");
// A line of the prompt files is at most a paragraph; "{{" would be read as a placeholder (backend/app/agents/prompts.py).
const text = snippet.slice(from, to).trim();
if (/\{\{\s*[a-z_]+\s*\}\}/.test(text)) throw new Error("The SDK's prompt holds a {{placeholder}}.");

const out = new URL("../../backend/agent_prompts/shared/surfaces_express.md", import.meta.url);
writeFileSync(out, `${text}\n`, "utf8");
console.log(`${out.pathname}: ${text.length} characters`);
