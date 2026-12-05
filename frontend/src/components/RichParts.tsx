import { Check, ChevronLeft, ChevronRight, Copy, MessageCircle, Phone, X } from "lucide-react";
import {
  Children,
  createContext,
  isValidElement,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import { PeekChip, SiteMark, StreamingContext } from "./LinkCard";

/**
 * The parts of rich text (components/Rich.tsx) that are more than words: what lib/richMarks.ts found in a reply,
 * drawn. A phone number to call, message or copy; a reference to copy; a long reply's sections, folded; a wide
 * table as cards; a reply's pictures at full size, one after another.
 */

async function copyText(value: string) {
  try {
    await navigator.clipboard.writeText(value);
    return true;
  } catch {
    return false;
  }
}

/** True for a moment after `mark()`: the tick that says a copy worked. */
function useJustDone(ms = 1400) {
  const [done, setDone] = useState(false);
  const timer = useRef(0);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  const mark = useCallback(() => {
    setDone(true);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setDone(false), ms);
  }, [ms]);
  return [done, mark] as const;
}

/** A reference the reply names (an order number, a PNR, a serial): a tap copies it. */
export function CopyRef({ value, children }: { value: string; children?: ReactNode }) {
  const [done, mark] = useJustDone();
  return (
    <button
      type="button"
      className={done ? "ref-chip done" : "ref-chip"}
      title={done ? "Copied" : "Copy"}
      aria-label={`Copy ${value}`}
      onClick={async () => (await copyText(value)) && mark()}
    >
      {children}
      {"⁠" /* a word joiner: the mark never wraps onto a line of its own */}
      {done ? (
        <Check size={11} strokeWidth={2.25} aria-hidden="true" />
      ) : (
        <Copy size={11} strokeWidth={2} aria-hidden="true" />
      )}
    </button>
  );
}

/** A phone number: a chip that opens what can be done with it. Calling is left out in the desktop app, which opens
 *  only web links; WhatsApp is offered when the number was written with its country code. */
export function PhoneChip({ number, intl, children }: { number: string; intl?: string; children?: ReactNode }) {
  const [at, setAt] = useState<{ left: number; top?: number; bottom?: number } | null>(null);
  const [done, mark] = useJustDone();
  const chip = useRef<HTMLButtonElement>(null);
  const open = !!at;

  const show = () => {
    const rects = chip.current?.getClientRects();
    const box = rects && rects[rects.length - 1];
    if (!box) return;
    const width = 208;
    const left = Math.max(12, Math.min(box.left, window.innerWidth - width - 12));
    const above = window.innerHeight - box.bottom < 170 && box.top > window.innerHeight - box.bottom;
    setAt(above ? { left, bottom: window.innerHeight - box.top + 6 } : { left, top: box.bottom + 6 });
  };
  useEffect(() => {
    if (!open) return;
    const close = () => setAt(null);
    const outside = (event: Event) => {
      const target = event.target as Element | null;
      if (!target?.closest?.(".chip-menu") && !chip.current?.contains(target as Node)) close();
    };
    const escape = (event: KeyboardEvent) => event.key === "Escape" && close();
    // The menu is placed once, so it goes when anything under it moves.
    window.addEventListener("scroll", close, true);
    window.addEventListener("resize", close);
    document.addEventListener("pointerdown", outside, true);
    document.addEventListener("keydown", escape);
    return () => {
      window.removeEventListener("scroll", close, true);
      window.removeEventListener("resize", close);
      document.removeEventListener("pointerdown", outside, true);
      document.removeEventListener("keydown", escape);
    };
  }, [open]);

  return (
    <>
      <button
        ref={chip}
        type="button"
        className="phone-chip"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => (open ? setAt(null) : show())}
      >
        <Phone size={11} strokeWidth={2} aria-hidden="true" />
        {"⁠"}
        {children}
      </button>
      {at &&
        createPortal(
          <div className="chip-menu" role="menu" style={at} onClick={(event) => event.stopPropagation()}>
            {!window.relay && (
              <a role="menuitem" href={`tel:${number}`} onClick={() => setAt(null)}>
                <Phone size={14} strokeWidth={1.75} aria-hidden="true" />
                Call
              </a>
            )}
            {intl && (
              <a
                role="menuitem"
                href={`https://wa.me/${intl}`}
                target="_blank"
                rel="noopener noreferrer"
                onClick={() => setAt(null)}
              >
                <MessageCircle size={14} strokeWidth={1.75} aria-hidden="true" />
                WhatsApp
              </a>
            )}
            <button
              type="button"
              role="menuitem"
              onClick={async () => {
                if (!(await copyText(number))) return;
                mark();
                window.setTimeout(() => setAt(null), 600);
              }}
            >
              {done ? (
                <Check size={14} strokeWidth={2} aria-hidden="true" />
              ) : (
                <Copy size={14} strokeWidth={1.75} aria-hidden="true" />
              )}
              {done ? "Copied" : "Copy number"}
            </button>
          </div>,
          document.body,
        )}
    </>
  );
}

/** A source under "Sources:": a small chip led by the site's icon (its first letter when there is none), the words
 *  that named it ("YouTube", "Reddit, r/x"), its title, and the caret that opens its card. */
export function SourceChip({ href, lead, note, children }: { href: string; lead?: string; note?: string; children?: ReactNode }) {
  const streaming = useContext(StreamingContext);
  let host = "";
  try {
    host = new URL(href).hostname.replace(/^www\./, "");
  } catch {
    // not an address: the chip shows its words alone
  }
  const web = /^https?:\/\//i.test(href) && !!host;
  const parts = Children.toArray(children);
  const label = parts.every((c) => typeof c === "string") ? parts.join("") : undefined;
  const link = (
    <a href={href} title={host || undefined} target="_blank" rel="noopener noreferrer">
      <SiteMark host={host} className="src-mono" iconClass="src-icon" />
      {lead && <span className="src-lead">{lead}</span>}
      <span className="src-t">{children}</span>
      {note && <span className="src-lead">{note}</span>}
    </a>
  );
  return web ? (
    <PeekChip href={href} label={label} hidden={streaming} className="src-chip">
      {link}
    </PeekChip>
  ) : (
    <span className="src-chip">{link}</span>
  );
}

/** Which of the reply's blocks this is: a section that opens the reply is its lead, and starts unfolded. */
export const BlockIndex = createContext(-1);

/** One section of a long reply: its heading, a line of what it says, and its body once opened. */
export function Fold({ summary, children }: { summary?: string; children?: ReactNode }) {
  const lead = useContext(BlockIndex) === 0;
  const [open, setOpen] = useState(lead);
  const [drawn, setDrawn] = useState(lead); // the body is drawn the first time it is opened, then kept
  const [head, body] = Children.toArray(children).filter((child) => typeof child !== "string" || child.trim());
  const heading = isValidElement<{ children?: ReactNode }>(head) ? head : null;
  const Heading = (heading && typeof heading.type === "string" ? heading.type : "h3") as "h3";
  return (
    <section className={open ? "fold open" : "fold"}>
      <Heading className="fold-head">
        <button
          type="button"
          aria-expanded={open}
          onClick={() => {
            setOpen((was) => !was);
            setDrawn(true);
          }}
        >
          <ChevronRight className="fold-mark" size={14} strokeWidth={2} aria-hidden="true" />
          <span className="fold-title">{heading ? heading.props.children : head}</span>
          {!open && summary && <span className="fold-sum">{summary}</span>}
        </button>
      </Heading>
      {drawn && <div hidden={!open}>{body}</div>}
    </section>
  );
}

const NARROW_COLUMN = 104; // px a column needs to read as a column

/** A table. With three columns or more and too little room for them, each row is drawn as a card: its first cell
 *  the title, the others under it beside their column's heading (the cells carry it as `data-label`). */
export function Table({
  cols,
  children,
  ...props
}: { cols: number; children?: ReactNode } & React.TableHTMLAttributes<HTMLTableElement>) {
  const wrap = useRef<HTMLDivElement>(null);
  const [cards, setCards] = useState(false);
  const state = useRef({ cards: false, need: 0 });
  state.current.cards = cards;
  useLayoutEffect(() => {
    const box = wrap.current;
    if (!box || cols < 3) return;
    const measure = () => {
      const width = box.clientWidth;
      if (!width) return; // not on screen (inside a folded section): measured when it is
      // What the table needs is read while it is a table; as cards it always fits.
      if (!state.current.cards) state.current.need = (box.firstElementChild as HTMLElement | null)?.scrollWidth ?? 0;
      setCards(state.current.need > width + 1 || width / cols < NARROW_COLUMN);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(box);
    return () => observer.disconnect();
  }, [cols]);
  return (
    <div ref={wrap} className={cards ? "table-wrap cards" : "table-wrap"}>
      <table {...props}>{children}</table>
    </div>
  );
}

/** A reply's pictures, for showing one at full size and moving to the next. */
export type Shot = { src: string; alt: string };
export const Pictures = createContext<{ open: (src: string) => void } | null>(null);

/** One of a reply's pictures over the whole window: arrows, the arrow keys or a swipe move through them. `url` is
 *  the picture once loaded (Rich.tsx loads it, as it does the small one). */
export function Lightbox({
  shots,
  index,
  url,
  failed,
  onMove,
  onClose,
}: {
  shots: Shot[];
  index: number;
  url: string | null;
  failed: boolean;
  onMove: (index: number) => void;
  onClose: () => void;
}) {
  const shot = shots[index];
  const many = shots.length > 1;
  const step = useCallback(
    (by: number) => many && onMove((index + by + shots.length) % shots.length),
    [many, index, shots.length, onMove],
  );
  useEffect(() => {
    // Heard first and kept: Escape must not also close a sheet under the picture, nor an arrow scroll the page.
    const key = (event: KeyboardEvent) => {
      if (!["Escape", "ArrowRight", "ArrowLeft"].includes(event.key)) return;
      event.preventDefault();
      event.stopPropagation();
      if (event.key === "Escape") onClose();
      else step(event.key === "ArrowRight" ? 1 : -1);
    };
    document.addEventListener("keydown", key, true);
    return () => document.removeEventListener("keydown", key, true);
  }, [onClose, step]);
  const down = useRef<number | null>(null);
  if (!shot) return null;
  return createPortal(
    <div
      className="lightbox"
      role="dialog"
      aria-modal="true"
      aria-label={shot.alt || "Picture"}
      // Drawn over the window but still inside the reply as React sees it: a click here is not a click on the reply.
      onClick={(event) => {
        event.stopPropagation();
        if (event.target === event.currentTarget) onClose();
      }}
      onPointerDown={(event) => (down.current = event.clientX)}
      onPointerUp={(event) => {
        const moved = down.current === null ? 0 : event.clientX - down.current;
        down.current = null;
        if (Math.abs(moved) > 48) step(moved < 0 ? 1 : -1);
      }}
    >
      <div className="lightbox-bar">
        {many && (
          <span className="lightbox-count">
            {index + 1} / {shots.length}
          </span>
        )}
        <button type="button" className="lightbox-btn" aria-label="Close" onClick={onClose}>
          <X size={18} strokeWidth={1.75} />
        </button>
      </div>
      {many && (
        <button type="button" className="lightbox-btn prev" aria-label="Previous picture" onClick={() => step(-1)}>
          <ChevronLeft size={20} strokeWidth={1.75} />
        </button>
      )}
      {url ? (
        <img src={url} alt={shot.alt} draggable={false} />
      ) : (
        <span className={failed ? "lightbox-wait failed" : "lightbox-wait"}>
          {failed ? "This picture is no longer kept." : ""}
        </span>
      )}
      {many && (
        <button type="button" className="lightbox-btn next" aria-label="Next picture" onClick={() => step(1)}>
          <ChevronRight size={20} strokeWidth={1.75} />
        </button>
      )}
      {shot.alt && <p className="lightbox-cap">{shot.alt}</p>}
    </div>,
    document.body,
  );
}
