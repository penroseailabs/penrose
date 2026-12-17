import { basicCatalog } from "@a2ui/web_core/catalogs/basic/v1";

/**
 * The A2UI components a reply's surface may use: A2UI's basic catalog (v1.0) without Video, AudioPlayer and Icon.
 * No Icon: the catalog draws one with the Material Icons font, which this app does not ship, so a name would show as
 * a word. No Video or AudioPlayer: nothing a reply shows plays from an address.
 *
 * `Image` and `openUrl` are kept, so a card can show its thing and open its page. A picture loads without a tap, so
 * the window never fetches one from an address the model wrote: SurfaceView.tsx draws `Image` itself, and shows only
 * the run's own pictures (`/api/...`, from `image:N`) or the preview picture of a page, which the computer reads
 * (backend/app/linkpreview.py) and hands back as a data: URL. `openUrl` opens what a link in the reply opens: a new
 * tab, which the desktop app sends to the system browser (desktop/src/main.js).
 *
 * The same catalog draws a surface (components/SurfaceView.tsx) and writes the orchestrator's instructions
 * (scripts/a2ui-prompt.mjs), so the model is never told of a component the window would refuse.
 */
const WITHOUT_COMPONENTS = new Set(["Video", "AudioPlayer", "Icon"]);

export const surfaceCatalog = basicCatalog.withEntries(
  [...basicCatalog.components.values()].filter((component) => !WITHOUT_COMPONENTS.has(component.name)),
  [...basicCatalog.functions.values()],
);
