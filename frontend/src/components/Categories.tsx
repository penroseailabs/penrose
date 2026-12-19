import { useEffect, useRef, useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import type { Category } from "../api";
import { DEFAULT_GLYPH, freeHue, GLYPH_KEYS, glyphIcon, HUES, hueStyle } from "../lib/categories";
import type { Workspace } from "../lib/useWorkspace";
import CategoryTile from "./CategoryTile";
import Sheet from "./Sheet";

type Props = {
  ws: Workspace;
  /** Opened to add one: a new row waits, its name focused. */
  fresh?: boolean;
  /** The chat to file under the new category once it exists (the header's "New category…"). */
  file?: string;
  onClose: () => void;
};

/** What a row edits: a saved category's fields, or a new one's before it is saved. */
type Fields = Pick<Category, "name" | "glyph" | "hue" | "about">;

const NAME_MAX = 24;
const ABOUT_MAX = 300;

/** The user's categories: each one's tile (glyph and hue), name and what belongs in it; add and delete. */
export default function CategoriesSheet({ ws, fresh, file, onClose }: Props) {
  // A category being added: shown as a row until its name is first committed, which creates it.
  const [draft, setDraft] = useState<Fields | null>(() =>
    fresh ? { name: "", glyph: DEFAULT_GLYPH, hue: freeHue(ws.categories), about: "" } : null,
  );
  // The new row, every time one is added, so its name field takes the focus.
  const [draftKey, setDraftKey] = useState(0);

  function add() {
    setDraft({ name: "", glyph: DEFAULT_GLYPH, hue: freeHue(ws.categories), about: "" });
    setDraftKey((n) => n + 1);
  }

  /** Create the drafted category with these fields; the header's chat is filed under it. */
  async function create(fields: Fields) {
    const made = await ws.createCategory(fields);
    setDraft(null);
    const chat = file ? ws.chats.find((c) => c.id === file) : undefined;
    if (chat) void ws.setChatCategory(chat, made.id);
  }

  return (
    <Sheet title="Categories" onClose={onClose} className="categories">
      <div className="cat-body scroll">
        <p className="sheet-lede">
          penrose files each chat on its own, and makes a category when several chats share a subject. Add your own
          and it moves the chats that belong there. A chat you move yourself stays where you put it.
        </p>
        <ul className="cat-list">
          {/* While a new row is being saved, the copy shown at once in the list (useWorkspace createCategory) waits
              behind it, so the category is not on screen twice. */}
          {ws.categories
            .filter((c) => !(draft && c.id.startsWith("local-")))
            .map((category) => (
              <CategoryRow
                key={category.id}
                value={category}
                onSave={async (patch) => void (await ws.updateCategory(category.id, patch))}
                onDelete={() => void ws.deleteCategory(category)}
              />
            ))}
          {draft && (
            <CategoryRow
              key={`draft-${draftKey}`}
              value={draft}
              draft
              onSave={async (patch) => {
                const next = { ...draft, ...patch };
                // Created when it first has a name; until then glyph, hue and about stay with the row.
                if (next.name.trim()) await create({ ...next, name: next.name.trim() });
                else setDraft(next);
              }}
              onDelete={() => setDraft(null)}
            />
          )}
        </ul>
        {!draft && (
          <button className="btn cat-new" onClick={add}>
            <Plus size={14} /> New category
          </button>
        )}
      </div>
    </Sheet>
  );
}

type RowProps = {
  value: Fields & Pick<Category, "made_by">;
  /** A new category, not saved yet: its name is focused, and it goes if its name is left empty. */
  draft?: boolean;
  /** Save a change; throws with the server's reason (a name in use) when it was not saved. */
  onSave: (patch: Partial<Fields>) => Promise<void>;
  onDelete: () => void;
};

/** One category: its tile opens the glyph and hue picker; name and about save when left or on Enter. */
function CategoryRow({ value, draft, onSave, onDelete }: RowProps) {
  const [name, setName] = useState(value.name);
  const [about, setAbout] = useState(value.about);
  const [picking, setPicking] = useState(false);
  const [error, setError] = useState("");
  const row = useRef<HTMLLIElement>(null);
  const nameField = useRef<HTMLInputElement>(null);
  // What the server has, shown again when it changes elsewhere (penrose, another window) and the field is not being
  // written in.
  useEffect(() => {
    if (document.activeElement !== nameField.current) setName(value.name);
  }, [value.name]);
  useEffect(() => setAbout((now) => (now === value.about ? now : value.about)), [value.about]);
  useEffect(() => {
    if (draft) nameField.current?.focus();
  }, [draft]);

  async function save(patch: Partial<Fields>) {
    setError("");
    try {
      await onSave(patch);
    } catch (e) {
      setError((e as Error).message);
    }
  }
  function commitName(event?: React.FocusEvent) {
    const next = name.trim();
    if (!next) {
      // A new row left without a name is dropped, unless the focus only moved within it (to its tile or about).
      if (draft && !row.current?.contains(event?.relatedTarget as Node | null)) onDelete();
      else setName(value.name);
      return;
    }
    if (next !== value.name || draft) void save({ name: next });
  }
  function commitAbout() {
    const next = about.trim();
    if (next !== value.about) void save({ about: next });
  }

  const Icon = glyphIcon(value.glyph);
  return (
    <li ref={row} className={`cat-row ${draft ? "draft" : ""}`} style={hueStyle(value.hue)}>
      <div className="cat-row-main">
        <button
          className={`cat-row-tile ${picking ? "on" : ""}`}
          aria-label={`Glyph and colour of ${value.name || "the new category"}`}
          aria-expanded={picking}
          title="Glyph and colour"
          onClick={() => setPicking((v) => !v)}
        >
          <CategoryTile category={value} size={36} />
        </button>
        <div className="cat-fields">
          <input
            ref={nameField}
            className="cat-name"
            value={name}
            maxLength={NAME_MAX}
            placeholder="Name"
            aria-label="Name"
            aria-invalid={!!error || undefined}
            onChange={(e) => (setName(e.target.value), setError(""))}
            onBlur={commitName}
            onKeyDown={(e) => {
              if (e.key === "Enter") e.currentTarget.blur();
              if (e.key === "Escape" && !draft) (e.stopPropagation(), setName(value.name), setError(""));
            }}
          />
          <textarea
            className="cat-about"
            value={about}
            rows={1}
            maxLength={ABOUT_MAX}
            placeholder="What belongs here, and anything penrose should know when working on it"
            aria-label={`About ${value.name || "the new category"}`}
            onChange={(e) => setAbout(e.target.value)}
            onBlur={commitAbout}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) (e.preventDefault(), e.currentTarget.blur());
            }}
          />
          {value.made_by === "agent" && <p className="cat-made">Made by penrose from your chats</p>}
          {error && (
            <p className="note err cat-error" role="alert">
              {error}
            </p>
          )}
        </div>
        <button
          className="ib cat-delete"
          aria-label={draft ? "Discard the new category" : `Delete ${value.name}`}
          title={draft ? "Discard" : "Delete"}
          onClick={onDelete}
        >
          <Trash2 size={14} />
        </button>
      </div>
      {picking && (
        <div className="cat-picker" role="group" aria-label="Glyph and colour">
          <div className="cat-glyphs">
            {GLYPH_KEYS.map((key) => {
              const Glyph = glyphIcon(key);
              const on = key === value.glyph;
              return (
                <button
                  key={key}
                  className={`cat-glyph ${on ? "on" : ""}`}
                  aria-label={key}
                  aria-pressed={on}
                  title={key}
                  onClick={() => !on && void save({ glyph: key })}
                >
                  <Glyph size={15} strokeWidth={2} />
                </button>
              );
            })}
          </div>
          <div className="cat-hues">
            {HUES.map((hue) => {
              const on = hue === value.hue;
              return (
                <button
                  key={hue}
                  className={`cat-hue ${on ? "on" : ""}`}
                  style={hueStyle(hue)}
                  aria-label={hue}
                  aria-pressed={on}
                  title={hue}
                  onClick={() => !on && void save({ hue })}
                >
                  {on && <Icon size={11} strokeWidth={2.6} />}
                </button>
              );
            })}
          </div>
        </div>
      )}
    </li>
  );
}
