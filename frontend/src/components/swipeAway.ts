import { useRef, type MouseEvent, type PointerEvent } from "react";

const START = 10; // px sideways before it counts as a swipe, not a tap or a scroll
const AWAY = 0.35; // of the card's width: let go past it and the card leaves

/** A card the user can swipe sideways off the screen (a finger, a pen or a mouse drag) to dismiss it. It follows the
 * pointer, fades as it goes, and springs back when let go short of the edge. A vertical move is left to the page's
 * scrolling (the card says touch-action: pan-y), a press in a text field to the field, and a drag that started on a
 * button does not also click it. */
export function useSwipeAway(onAway: () => Promise<boolean> | void, enabled = true) {
  const from = useRef<{ x: number; y: number; id: number; moving: boolean } | null>(null);
  const dragged = useRef(false);

  const place = (card: HTMLElement, dx: number, animate: boolean) => {
    card.style.transition = animate ? "transform 180ms ease, opacity 180ms ease" : "none";
    card.style.transform = dx ? `translateX(${dx}px)` : "";
    card.style.opacity = dx ? String(Math.max(0.15, 1 - Math.abs(dx) / card.offsetWidth)) : "";
  };

  return {
    style: { touchAction: "pan-y" as const },
    onPointerDown(e: PointerEvent<HTMLElement>) {
      dragged.current = false;
      if (!enabled || e.button > 0 || (e.target as HTMLElement).closest("input, textarea, select")) return;
      from.current = { x: e.clientX, y: e.clientY, id: e.pointerId, moving: false };
    },
    onPointerMove(e: PointerEvent<HTMLElement>) {
      const s = from.current;
      if (!s || s.id !== e.pointerId) return;
      const dx = e.clientX - s.x;
      const dy = e.clientY - s.y;
      if (!s.moving) {
        if (Math.abs(dy) > START && Math.abs(dy) > Math.abs(dx)) {
          from.current = null; // a scroll
          return;
        }
        if (Math.abs(dx) < START) return;
        s.moving = dragged.current = true;
        e.currentTarget.setPointerCapture(e.pointerId);
      }
      place(e.currentTarget, dx, false);
    },
    onPointerUp(e: PointerEvent<HTMLElement>) {
      const s = from.current;
      from.current = null;
      if (!s?.moving) return;
      const card = e.currentTarget;
      const dx = e.clientX - s.x;
      if (Math.abs(dx) > card.offsetWidth * AWAY) {
        place(card, Math.sign(dx) * card.offsetWidth * 1.2, true);
        // Not dismissed after all (the send failed): the card comes back rather than staying hidden.
        void Promise.resolve(onAway()).then((ok) => ok === false && place(card, 0, true));
      } else {
        place(card, 0, true);
      }
    },
    onPointerCancel(e: PointerEvent<HTMLElement>) {
      if (from.current?.moving) place(e.currentTarget, 0, true);
      from.current = null;
    },
    onClickCapture(e: MouseEvent<HTMLElement>) {
      if (dragged.current) {
        dragged.current = false;
        e.preventDefault();
        e.stopPropagation();
      }
    },
  };
}
