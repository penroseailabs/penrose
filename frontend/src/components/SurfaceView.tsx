import { type ReactNode, useContext, useEffect, useRef, useState } from "react";
import { A2uiGenerator, type AnswerPart, CatalogConfig, ExpressFormatFactory, StreamedAnswer } from "@a2ui/agent";
import { A2uiSurface, MarkdownComponentContext, type ReactCatalogComponent } from "@a2ui/react";
import { MessageProcessor, type SurfaceModel } from "@a2ui/web_core";
import { surfaceCatalog } from "../lib/surfaceCatalog";
import Rich from "./Rich";
import { Source, SurfaceActions } from "./Surface";
import { surfaceImage } from "./SurfaceImage";

/**
 * Draws one A2UI surface from its A2UI Express source (components/Surface.tsx loads this on demand).
 *
 * The window is both sides of A2UI here. The agent side (@a2ui/agent) reads the Express source as it streams and
 * compiles each finished statement into A2UI messages, checked against the catalog; the renderer side
 * (@a2ui/web_core, @a2ui/react) applies them and draws. Nothing the model wrote is run: a component is one of the
 * catalog's (lib/surfaceCatalog.ts) or the block is refused.
 */
const generator = new A2uiGenerator([new CatalogConfig(surfaceCatalog)], undefined, new ExpressFormatFactory());
const reader = generator.createProcessor({ "1.0": { supportedCatalogIds: [surfaceCatalog.id] } });
// What draws it: the same catalog (and id), with `Image` drawn by the app (SurfaceImage.tsx), never from the address
// the model wrote.
const drawn = surfaceCatalog.copyWith({
  components: [...surfaceCatalog.components.values()].map((component) => (component.name === "Image" ? surfaceImage : component)),
});

type Action = { name: string; context?: Record<string, unknown>; userMessage?: string };

const say = (value: unknown): string =>
  typeof value === "string" ? value : Array.isArray(value) ? value.map(say).join(", ") : JSON.stringify(value);

/** A tap as the user's own words: the sentence the button carries (or its event's name, read as words), then what
 *  the surface's fields hold, one per line. */
export function actionMessage({ name, context, userMessage }: Action): string {
  const lead = userMessage?.trim() || name.replace(/[_-]+/g, " ").replace(/^./, (c) => c.toUpperCase());
  const filled = Object.entries(context ?? {}).filter(([, value]) => value !== "" && value != null);
  return [lead, ...filled.map(([key, value]) => `${key}: ${say(value)}`)].join("\n");
}

/** One surface being read: what was fed so far, and the renderer it is drawn from. */
type Drawing = { renderer: MessageProcessor; answer: StreamedAnswer; fed: string; closed: boolean };

function begin(onAction: (action: Action) => void): Drawing {
  const renderer = new MessageProcessor([drawn], (action) => onAction(action as Action));
  return { renderer, answer: new StreamedAnswer(reader, { renderer }), fed: "", closed: false };
}

/** A surface's `Text` takes markdown: drawn as the rest of the reply is, by the app's own rules for links. */
const TextMarkdown = ({ markdown }: { markdown: string }) => <Rich>{markdown}</Rich>;

type Props = { source: string; complete: boolean; waiting: ReactNode };

export default function SurfaceView({ source, complete, waiting }: Props) {
  const actions = useContext(SurfaceActions);
  const latest = useRef(actions);
  latest.current = actions;
  const drawing = useRef<Drawing | null>(null);
  const [parts, setParts] = useState<readonly AnswerPart[]>([]);
  const [broken, setBroken] = useState(false);

  useEffect(() => {
    const text = `<a2ui>\n${source}${complete ? "\n</a2ui>" : ""}`;
    let now = drawing.current;
    // Only ever fed forwards: a source that is not the one being read with more at its end is read from the start.
    if (!now || now.closed || !text.startsWith(now.fed)) {
      now?.renderer.dispose();
      now = drawing.current = begin((action) => {
        const to = latest.current;
        if (to && !to.disabled) to.send(actionMessage(action));
      });
    }
    try {
      now.answer.feed(text.slice(now.fed.length));
      now.fed = text;
      if (complete) {
        now.answer.close();
        now.closed = true;
      }
      setBroken(false);
    } catch (error) {
      console.error(error);
      now.closed = true;
      setBroken(true);
    }
    setParts(now.answer.parts);
  }, [source, complete]);

  useEffect(
    () => () => {
      drawing.current?.renderer.dispose();
      drawing.current = null;
    },
    [],
  );

  const surfaces = parts.filter((part) => part.type === "surface");
  const refused = broken || parts.some((part) => part.type === "error");
  if (!surfaces.length) {
    if (!complete && !refused) return waiting;
    return <Source source={source} note="This card could not be drawn. What penrose wrote for it:" />;
  }
  return (
    <MarkdownComponentContext.Provider value={TextMarkdown}>
      {surfaces.map((part) => (
        <div key={part.surface.id} className="surface-card" inert={!actions || actions.disabled}>
          {/* The basic catalog's components are web components, which the React renderer draws as they are. */}
          <A2uiSurface surface={part.surface as unknown as SurfaceModel<ReactCatalogComponent>} />
        </div>
      ))}
    </MarkdownComponentContext.Provider>
  );
}
