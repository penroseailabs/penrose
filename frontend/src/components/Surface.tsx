import { Component, createContext, lazy, type ReactNode, Suspense } from "react";
import { useIsCodeFenceIncomplete } from "streamdown";

/**
 * What a tap or a filled-in form on a surface does: it goes out as the user's own next message (the words the
 * surface's button carries, with what the user chose or typed). Given by the conversation; where nothing gives it (a
 * trace, a briefing), a surface is shown and cannot be used. `disabled` while penrose is working or a message is
 * on its way.
 */
export const SurfaceActions = createContext<{ send: (message: string) => void; disabled: boolean } | null>(null);

// The compiler and the renderer are large and most replies have no surface: they load with the first one.
const SurfaceView = lazy(() => import("./SurfaceView"));

/** A surface the window cannot draw shows its source, never a broken reply. */
class Fallback extends Component<{ source: string; children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch(error: Error) {
    console.error(error);
  }

  render() {
    return this.state.failed ? <Source source={this.props.source} /> : this.props.children;
  }
}

export function Source({ source, note }: { source: string; note?: string }) {
  return (
    <>
      {note && <p className="surface-note">{note}</p>}
      <pre>
        <code>{source}</code>
      </pre>
    </>
  );
}

const Waiting = () => <div className="surface-wait" role="status" aria-label="Drawing" />;

/**
 * A code fence tagged `a2ui` in rich text (lib/surfaceBlocks.ts makes one of each `<a2ui>` block): an A2UI surface,
 * written in A2UI Express, drawn as the card, buttons or form it describes. While the block is still being written
 * the surface fills in statement by statement.
 */
export default function Surface({ source }: { source: string }) {
  const writing = useIsCodeFenceIncomplete();
  return (
    <Fallback source={source}>
      <Suspense fallback={<Waiting />}>
        <SurfaceView source={source} complete={!writing} waiting={<Waiting />} />
      </Suspense>
    </Fallback>
  );
}
