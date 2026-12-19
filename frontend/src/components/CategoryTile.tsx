import { Plus } from "lucide-react";
import type { Category } from "../api";
import { glyphIcon, hueStyle } from "../lib/categories";

type Props = {
  /** The category to show; none draws the hollow well that stands for "no category". */
  category?: Pick<Category, "glyph" | "hue"> | null;
  /** 16 in task rows, 20 in the header, the menus and the list's sections, 36 in the editor. */
  size?: 16 | 20 | 28 | 36;
  /** The hollow well shows a small "+" where it is a button that files the chat. */
  add?: boolean;
  className?: string;
};

/**
 * A category's mark: a small glossy clay bead in its hue with its glyph in white (categories.css .cat-tile). The one
 * place a category's colour shows at full strength, so colour stays in small objects and never in large fills.
 */
export default function CategoryTile({ category, size = 20, add, className = "" }: Props) {
  const box = { width: size, height: size } as React.CSSProperties;
  if (!category) {
    return (
      <span className={`cat-tile none ${className}`} style={box} aria-hidden="true">
        {add && <Plus size={Math.round(size * 0.55)} strokeWidth={2.2} />}
      </span>
    );
  }
  const Icon = glyphIcon(category.glyph);
  return (
    <span className={`cat-tile ${className}`} style={{ ...box, ...hueStyle(category.hue) }} aria-hidden="true">
      <Icon size={Math.round(size * 0.58)} strokeWidth={2.2} />
    </span>
  );
}
