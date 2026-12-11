import { basicCatalog } from "@a2ui/web_core/catalogs/basic/v1";

/**
 * The A2UI components a reply's surface may use: A2UI's basic catalog (v1.0) without what would make the user's
 * window fetch from an address the agent wrote. A reply never loads anything from outside this app (see
 * components/Rich.tsx), so there is no Image, Video or AudioPlayer, and no `openUrl`; pictures and links stay in the
 * markdown around a surface, where the app's own rules apply to them. No Icon either: the catalog draws one with the
 * Material Icons font, which this app does not ship, so a name would show as a word.
 *
 * The same catalog draws a surface (components/SurfaceView.tsx) and writes the orchestrator's instructions
 * (scripts/a2ui-prompt.mjs), so the model is never told of a component the window would refuse.
 */
const WITHOUT_COMPONENTS = new Set(["Image", "Video", "AudioPlayer", "Icon"]);
const WITHOUT_FUNCTIONS = new Set(["openUrl"]);

export const surfaceCatalog = basicCatalog.withEntries(
  [...basicCatalog.components.values()].filter((component) => !WITHOUT_COMPONENTS.has(component.name)),
  [...basicCatalog.functions.values()].filter((fn) => !WITHOUT_FUNCTIONS.has(fn.name)),
);
