// Reads replies saved as text files and says whether each one's <a2ui> blocks compile with the window's own
// compiler and catalog (src/lib/surfaceCatalog.ts), fed in pieces as a streamed reply is. For trying a model or a
// change to backend/agent_prompts/shared/surfaces.md without the app:
//
//   node --experimental-strip-types scripts/a2ui-check.mjs <folder of .txt replies>
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { A2uiGenerator, CatalogConfig, ExpressFormatFactory, StreamedAnswer } from "@a2ui/agent";
import { MessageProcessor } from "@a2ui/web_core";
import { surfaceCatalog } from "../src/lib/surfaceCatalog.ts";

const folder = process.argv[2];
if (!folder) throw new Error("Give the folder that holds the replies.");
const reader = new A2uiGenerator([new CatalogConfig(surfaceCatalog)], undefined, new ExpressFormatFactory()).createProcessor({
  "1.0": { supportedCatalogIds: [surfaceCatalog.id] },
});
let ok = 0;
let failed = 0;
for (const file of readdirSync(folder).filter((name) => name.endsWith(".txt")).sort()) {
  const text = readFileSync(join(folder, file), "utf8");
  // Each block is a surface of its own in the window (src/components/SurfaceView.tsx), so each is read on its own.
  const blocks = [...text.matchAll(/<a2ui>[\s\S]*?(?:<\/a2ui>|$)/g)].map((match) => match[0]);
  let surfaces = 0;
  const errors = [];
  for (const block of blocks) {
    const answer = new StreamedAnswer(reader, { renderer: new MessageProcessor([surfaceCatalog]) });
    try {
      for (let i = 0; i < block.length; i += 25) answer.feed(block.slice(i, i + 25));
      answer.close();
    } catch (error) {
      errors.push(String(error?.message ?? error));
    }
    errors.push(...answer.parts.filter((part) => part.type === "error").map((part) => String(part.error?.message)));
    if (answer.parts.some((part) => part.type === "surface")) surfaces++;
  }
  const count = {};
  for (const [, name] of text.matchAll(/\b([A-Z][A-Za-z]+)\(/g))
    if (surfaceCatalog.components.has(name)) count[name] = (count[name] || 0) + 1;
  const fine = !errors.length && surfaces === blocks.length;
  fine ? ok++ : failed++;
  const messages = (text.match(/userMessage=/g) || []).length;
  console.log(
    `${file}: ${blocks.length} block(s), ${surfaces} drawn, ${fine ? "OK" : "FAILED"}; ${count.Button || 0} button(s), ${messages} with userMessage; ${JSON.stringify(count)}`,
  );
  for (const message of errors) console.log(`   ${message.slice(0, 240)}`);
}
console.log(`ok ${ok}, failed ${failed}`);
