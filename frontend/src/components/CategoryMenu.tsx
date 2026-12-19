import { Check, Plus, SlidersHorizontal } from "lucide-react";
import type { Chat } from "../api";
import type { Workspace } from "../lib/useWorkspace";
import CategoryTile from "./CategoryTile";
import Popover from "./Popover";

type Props = {
  ws: Workspace;
  chat: Chat;
  /** Open the Categories sheet; `fresh` starts a new category there, and the chat is filed under it once it exists. */
  onCategories: (open?: { fresh?: boolean; file?: string }) => void;
};

/**
 * The open chat's category, as a tile before its title: a tap lists every category to file it under. A chat with
 * none shows the hollow well with a "+".
 */
export default function CategoryMenu({ ws, chat, onCategories }: Props) {
  const current = ws.categories.find((c) => c.id === chat.category);
  return (
    <Popover
      place="below-start"
      className="cat-menu"
      trigger={(props) => (
        <button
          className="cat-pick"
          aria-label={current ? `Category: ${current.name}` : "Choose a category"}
          title={current ? current.name : "Choose a category"}
          {...props}
        >
          <CategoryTile category={current} size={20} add={!current} />
        </button>
      )}
    >
      {(close) => (
        <>
          {ws.categories.map((category) => {
            const on = category.id === chat.category;
            return (
              <button
                key={category.id}
                className="menu-item"
                role="menuitemradio"
                aria-checked={on}
                onClick={() => (close(), ws.setChatCategory(chat, category.id))}
              >
                <CategoryTile category={category} size={20} />
                <span className="cat-menu-name">{category.name}</span>
                {on && <Check size={14} className="check" />}
              </button>
            );
          })}
          <button
            className="menu-item"
            role="menuitemradio"
            aria-checked={!current}
            onClick={() => (close(), ws.setChatCategory(chat, null))}
          >
            <CategoryTile size={20} />
            <span className="cat-menu-name">No category</span>
            {!current && <Check size={14} className="check" />}
          </button>
          <div className="menu-sep" />
          <button className="menu-item" onClick={() => (close(), onCategories({ fresh: true, file: chat.id }))}>
            <Plus size={14} /> New category…
          </button>
          <button className="menu-item" onClick={() => (close(), onCategories())}>
            <SlidersHorizontal size={14} /> Edit categories…
          </button>
        </>
      )}
    </Popover>
  );
}
