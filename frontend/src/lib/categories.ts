import {
  Baby,
  Bell,
  BookOpen,
  Briefcase,
  Camera,
  Car,
  Dumbbell,
  FileText,
  Gift,
  GraduationCap,
  HeartPulse,
  Home,
  Leaf,
  type LucideIcon,
  MessagesSquare,
  Music,
  PawPrint,
  Plane,
  Search,
  ShoppingCart,
  Star,
  Ticket,
  Utensils,
  Wallet,
  Wrench,
} from "lucide-react";
import type { Category, Chat } from "../api";

/** The glyphs a category can wear, by the key the backend stores. The backend checks keys against the same list. */
export const GLYPHS: Record<string, LucideIcon> = {
  cart: ShoppingCart,
  utensils: Utensils,
  plane: Plane,
  people: MessagesSquare,
  wallet: Wallet,
  briefcase: Briefcase,
  home: Home,
  search: Search,
  heart: HeartPulse,
  ticket: Ticket,
  book: BookOpen,
  car: Car,
  gift: Gift,
  camera: Camera,
  music: Music,
  dumbbell: Dumbbell,
  paw: PawPrint,
  baby: Baby,
  graduation: GraduationCap,
  wrench: Wrench,
  leaf: Leaf,
  star: Star,
  bell: Bell,
  file: FileText,
};
export const GLYPH_KEYS = Object.keys(GLYPHS);

/** The hues, in the order the picker shows them; each is a token in tokens.css (`--cat-<key>`). */
export const HUES = ["blue", "teal", "green", "olive", "amber", "orange", "rose", "purple", "indigo", "slate"] as const;

export const DEFAULT_GLYPH = "star";
const DEFAULT_HUE = "slate";

/** A glyph key's icon; one the app does not know (a newer backend, a hand-edited row) shows as a star. */
export function glyphIcon(key: string | undefined): LucideIcon {
  return (key && GLYPHS[key]) || GLYPHS[DEFAULT_GLYPH];
}

/** The CSS colour for a hue key, read by every category style through `--cat`; an unknown key is slate. */
export function hueVar(key: string | undefined): string {
  const hue = key && (HUES as readonly string[]).includes(key) ? key : DEFAULT_HUE;
  return `var(--cat-${hue})`;
}

/** The style that gives an element its category's hue (categories.css reads `--cat`). */
export function hueStyle(key: string | undefined): React.CSSProperties {
  return { "--cat": hueVar(key) } as React.CSSProperties;
}

/** The first hue no category wears yet, so a new one stands apart; all taken, the hues go round again. */
export function freeHue(categories: Category[]): string {
  const used = new Set(categories.map((c) => c.hue));
  return HUES.find((h) => !used.has(h)) ?? HUES[categories.length % HUES.length];
}

/** How many chats each category holds, by id. */
export function countByCategory(chats: Chat[]): Map<string, number> {
  const counts = new Map<string, number>();
  for (const chat of chats) if (chat.category) counts.set(chat.category, (counts.get(chat.category) || 0) + 1);
  return counts;
}
