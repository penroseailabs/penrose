import { forwardRef, useEffect, useMemo, useRef, useState } from "react";
import { AudioLines, Brain, ChevronRight, MessageSquare, Plus, Search, Settings2, SlidersHorizontal } from "lucide-react";
import type { Category, Chat } from "../api";
import { COMPANION } from "../companion/flag";
import { hueStyle } from "../lib/categories";
import { dayLabel, phoneStatus, taskSign } from "../lib/status";
import type { Workspace } from "../lib/useWorkspace";
import CategoryTile from "./CategoryTile";
import { ForYouSide } from "./ForYou";

type Props = {
  ws: Workspace;
  onSettings: () => void;
  onMemory: () => void;
  /** Open the Categories sheet. */
  onCategories: () => void;
  /** Start a new chat from the list (the window also closes the list: App.tsx). */
  onNewTask: () => void;
  /** Switch to the voice screen (the title bar's microphone does the same). */
  onVoice: () => void;
  /** The voice screen is the one showing: the row then switches to the chat view instead. */
  voice?: boolean;
  onChat?: () => void;
  /** A chat was picked from the list (the voice screen, which this list can open over, then gives way to it). */
  onPicked?: () => void;
  shortcut: string;
};

type Section = "tasks";

/** The chats with no category are a section too, under this key. */
const UNFILED = "";
const OPEN_KEY = "relay.sidebar.open";
/** The category sections left open (kept in this browser); null until the user has opened or closed one. */
function storedOpen(): string[] | null {
  try {
    const raw = localStorage.getItem(OPEN_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

type Group = { key: string; category?: Category; list: Chat[] };
/** An open section shows its newest chats; one with more than a few over that ends in a line that shows the rest. */
const NEWEST = 5;

/** What a section's line says of the chats inside, one mark per state with how many: at work, then what the user
 * has not looked at yet, by what it is (needs them, failed, or simply new). Always in this order. */
const MARKS = [
  { key: "work", dot: "work", one: "working", many: "working" },
  { key: "wait", dot: "wait", one: "needs you", many: "need you" },
  { key: "err", dot: "err", one: "couldn’t finish", many: "couldn’t finish" },
  { key: "fresh", dot: "fresh", one: "new", many: "new" },
] as const;
function tally(list: Chat[]) {
  const count = { work: 0, wait: 0, err: 0, fresh: 0 };
  for (const chat of list) {
    const sign = taskSign(chat);
    if (sign.tone === "work") count.work += 1;
    else if (sign.fresh) count[sign.tone === "wait" || sign.tone === "err" ? sign.tone : "fresh"] += 1;
  }
  return count;
}

/** A row's category tile. A chat penrose files while it is on screen gets its tile with a small pop, once. */
function RowTile({ category }: { category: Category | undefined }) {
  const before = useRef(category?.id);
  const [pop, setPop] = useState(false);
  useEffect(() => {
    if (!before.current && category) setPop(true);
    before.current = category?.id;
  }, [category?.id]); // eslint-disable-line react-hooks/exhaustive-deps
  return <CategoryTile category={category} size={16} className={pop ? "pop" : ""} />;
}

function storedFolded(): Section[] {
  try {
    return JSON.parse(localStorage.getItem("relay.sidebar.folded") || "[]");
  } catch {
    return [];
  }
}

/** The source list: new task, memory, search, and every task with its state at a glance, under a header that folds.
 * With categories, the tasks are one section per category, each folded to a line with its name and count; a search,
 * or a list with no categories, shows them by day. */
const Sidebar = forwardRef<HTMLInputElement, Props>(function Sidebar({ ws, onSettings, onMemory, onCategories, onNewTask, onVoice, voice, onChat, onPicked, shortcut }, searchRef) {
  const [query, setQuery] = useState("");
  const [folded, setFolded] = useState<Section[]>(storedFolded);
  // The category sections left open; null until the user opens or closes one (then the newest one is open).
  const [opened, setOpened] = useState<string[] | null>(storedOpen);
  // The task row being dragged onto a category's section (desktop only), by chat id, and the section under it.
  const [dragging, setDragging] = useState("");
  const [over, setOver] = useState<string | null>(null);
  // The open sections that show every chat, not only the newest (until they are closed).
  const [whole, setWhole] = useState<string[]>([]);
  const categories = ws.categories;
  const byId = useMemo(() => new Map(categories.map((c) => [c.id, c])), [categories]);
  const searching = !!query.trim();
  const filed = categories.length > 0;
  // Newest activity first: the chat's last run update (every message starts or steers a run), else its creation.
  const sorted = useMemo(() => {
    const recent = (chat: Chat) => chat.updated || chat.created;
    return [...ws.chats].sort((a, b) => recent(b) - recent(a));
  }, [ws.chats]);
  // By day: what a search finds (every chat, by title or by its category's name), and the whole list while there
  // are no categories.
  const mine = useMemo(() => {
    const q = query.trim().toLowerCase();
    const map = new Map<string, Chat[]>();
    for (const chat of sorted) {
      if (q) {
        const name = chat.category ? byId.get(chat.category)?.name.toLowerCase() : "";
        if (!chat.title.toLowerCase().includes(q) && !name?.includes(q)) continue;
      }
      const label = dayLabel(chat.updated || chat.created);
      map.set(label, [...(map.get(label) || []), chat]);
    }
    return [...map.entries()];
  }, [sorted, query, byId]);
  const keyOf = (chat: Chat) => (chat.category && byId.has(chat.category) ? chat.category : UNFILED);
  // By category: one section each, the one with the newest activity first, its chats newest first. A category with
  // no chats has a section only if it is the user's own, or while a row is dragged (it can still take the row).
  const groups = useMemo(() => {
    const map = new Map<string, Chat[]>();
    for (const chat of sorted) {
      const key = chat.category && byId.has(chat.category) ? chat.category : UNFILED;
      map.set(key, [...(map.get(key) || []), chat]);
    }
    const out: Group[] = [...map.entries()].map(([key, list]) => ({ key, category: byId.get(key), list }));
    for (const c of categories) {
      const own = c.made_by !== "starter" && c.made_by !== "agent";
      if (!map.has(c.id) && (dragging || own)) out.push({ key: c.id, category: c, list: [] });
    }
    if (dragging && !map.has(UNFILED)) out.push({ key: UNFILED, list: [] });
    return out;
  }, [sorted, byId, categories, dragging]);
  const current = ws.chats.find((chat) => chat.id === ws.chatId);
  const currentKey = current ? keyOf(current) : null;
  const shown = (key: string) => (opened ? opened.includes(key) : key === groups[0]?.key || key === currentKey);
  const keep = (next: string[]) => {
    setOpened(next);
    try {
      localStorage.setItem(OPEN_KEY, JSON.stringify(next));
    } catch {}
  };
  const toggle = (key: string) => {
    const now = groups.map((g) => g.key).filter(shown);
    keep(now.includes(key) ? now.filter((k) => k !== key) : [...now, key]);
    setWhole((all) => all.filter((k) => k !== key));
  };
  // The open chat's section opens with it: a chat picked from elsewhere, or one penrose has just filed.
  useEffect(() => {
    if (currentKey === null) return;
    setOpened((now) => (now && !now.includes(currentKey) ? [...now, currentKey] : now));
  }, [ws.chatId, currentKey]);
  useEffect(() => {
    if (!dragging) setOver(null);
  }, [dragging]);
  const phone = phoneStatus(ws.health, !!ws.device?.connected);
  const account = ws.googleAccount;

  const fold = (section: Section) =>
    setFolded((current) => {
      const next = current.includes(section) ? current.filter((s) => s !== section) : [...current, section];
      try {
        localStorage.setItem("relay.sidebar.folded", JSON.stringify(next));
      } catch {}
      return next;
    });
  // A search shows every match, folded or not.
  const open = (section: Section) => searching || !folded.includes(section);

  // The tasks show by category while there are categories and no search.
  const sectioned = filed && !searching;

  /** The desktop app's native menu on a row: delete, and move it to any category. */
  async function rowMenu(chat: Chat) {
    const items: ({ id: string; label: string } | "-")[] = [{ id: "delete", label: "Delete…" }];
    if (filed) {
      items.push("-");
      for (const c of categories) items.push({ id: `cat:${c.id}`, label: `${c.id === chat.category ? "✓ " : ""}Move to ${c.name}` });
      items.push({ id: "cat:", label: `${chat.category ? "" : "✓ "}No category` });
    }
    const chosen = await window.relay!.menu!(items);
    if (chosen === "delete") ws.deleteChat(chat);
    else if (chosen?.startsWith("cat:")) ws.setChatCategory(chat, chosen.slice(4) || null);
  }

  /** A task's row. In the by-day list it leads with its category's tile; inside its category's section it has none. */
  const row = (chat: Chat, tiled = true) => {
    // Its state as a dot: at work; needs the user or failed (hollow once they have looked); new. Its title is
    // bold while there is something in it they have not looked at.
    const sign = taskSign(chat);
    const dot = sign.tone === "work" || sign.tone === "wait" || sign.tone === "err" ? sign.tone : sign.fresh ? "fresh" : "";
    const looked = dot !== "work" && dot !== "" && !sign.fresh;
    // Rows are dragged onto a category's section to file them; only in the window (a drag on a phone is a scroll).
    const drag = filed && !COMPANION;
    return (
      <button
        key={chat.id}
        className={`task ${chat.id === ws.chatId ? "active" : ""} ${dragging === chat.id ? "dragged" : ""} ${sign.fresh ? "unread" : ""}`}
        onClick={() => {
          ws.selectChat(chat.id);
          onPicked?.();
        }}
        onPointerEnter={() => ws.prefetchChat(chat.id)}
        onContextMenu={(event) => {
          if (!window.relay?.menu) return;
          event.preventDefault();
          void rowMenu(chat);
        }}
        draggable={drag || undefined}
        onDragStart={
          drag
            ? (event) => {
                event.dataTransfer.setData("text/x-penrose-chat", chat.id);
                event.dataTransfer.effectAllowed = "move";
                setDragging(chat.id);
              }
            : undefined
        }
        onDragEnd={drag ? () => setDragging("") : undefined}
        title={chat.title}
        aria-current={chat.id === ws.chatId ? "page" : undefined}
      >
        {filed && tiled && <RowTile category={chat.category ? byId.get(chat.category) : undefined} />}
        <span className="t">{chat.title}</span>
        {dot && <span className={`sd ${dot} ${looked ? "looked" : ""}`} role="img" aria-label={sign.text} title={sign.text} />}
      </button>
    );
  };

  const header = (section: Section, title: string, count: number, extra?: React.ReactNode) => (
    <div className="side-section-head">
      <button className="side-section-toggle" onClick={() => fold(section)} aria-expanded={open(section)} disabled={searching}>
        <span>{title}</span>
        {!open(section) && !!count && <span className="count">{count}</span>}
        <ChevronRight size={12} className={open(section) ? "turned" : ""} />
      </button>
      {extra}
    </div>
  );

  /** One category's section: a line with its tile, name and count that opens onto its chats. A row dragged over
   * any part of it is filed there (taken out of its category, over the unfiled one). */
  const group = ({ key, category, list }: Group) => {
    const isOpen = shown(key);
    const name = category ? category.name : "Not filed";
    const holds = !isOpen && key === currentKey;
    // The newest few, unless the rest are only two or three more, or the open chat is among them.
    const short =
      !whole.includes(key) && list.length > NEWEST + 3 && !list.slice(NEWEST).some((chat) => chat.id === ws.chatId);
    const rows = short ? list.slice(0, NEWEST) : list;
    // The line counts the states of the chats it hides: all of them when closed, the older ones when cut short.
    const count = tally(isOpen ? (short ? list.slice(NEWEST) : []) : list);
    const marks = MARKS.filter((mark) => count[mark.key]);
    const said = marks.map((mark) => `${count[mark.key]} ${count[mark.key] === 1 ? mark.one : mark.many}`).join(", ");
    const unread = tally(list);
    const drop = dragging
      ? {
          onDragEnter: (event: React.DragEvent) => (event.preventDefault(), setOver(key)),
          onDragOver: (event: React.DragEvent) => {
            event.preventDefault();
            event.dataTransfer.dropEffect = "move";
            if (over !== key) setOver(key);
          },
          onDragLeave: (event: React.DragEvent) => {
            if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setOver((now) => (now === key ? null : now));
          },
          onDrop: (event: React.DragEvent) => {
            event.preventDefault();
            const chat = ws.chats.find((c) => c.id === dragging);
            setDragging("");
            if (chat && keyOf(chat) !== key) ws.setChatCategory(chat, key || null);
          },
        }
      : {};
    return (
      <section
        key={key || "none"}
        className={`cat-sec ${isOpen ? "open" : ""} ${over === key ? "over" : ""} ${holds ? "holds" : ""} ${unread.wait + unread.err + unread.fresh ? "unread" : ""}`}
        style={category ? hueStyle(category.hue) : undefined}
        {...drop}
      >
        <button
          className="cat-sec-head"
          onClick={() => toggle(key)}
          aria-expanded={isOpen}
          aria-label={`${name}, ${list.length} ${list.length === 1 ? "task" : "tasks"}${said ? `: ${said}` : ""}`}
          title={category?.about || undefined}
        >
          <CategoryTile category={category} size={20} />
          <span className="cat-sec-name">{name}</span>
          {!!marks.length && (
            <span className="cat-sec-marks" title={said} aria-hidden="true">
              {marks.map((mark) => (
                <span key={mark.key} className="cat-sec-mark">
                  <span className={`sd ${mark.dot}`} />
                  {count[mark.key] > 1 && count[mark.key]}
                </span>
              ))}
            </span>
          )}
          <span className="cat-sec-count">{list.length}</span>
          <ChevronRight size={12} className="cat-sec-chev" />
        </button>
        {isOpen && (
          <div className="cat-sec-body">
            {list.length ? rows.map((chat) => row(chat, false)) : <p className="side-empty">Nothing here yet.</p>}
            {short && (
              <button className="cat-sec-more" onClick={() => setWhole((all) => [...all, key])}>
                {list.length - NEWEST} more
              </button>
            )}
          </div>
        )}
      </section>
    );
  };

  const matches = mine.length;
  return (
    <aside className="side">
      <label className="field">
        <Search size={14} />
        <input
          ref={searchRef}
          placeholder="Search"
          aria-label="Search tasks"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => e.key === "Escape" && (setQuery(""), e.currentTarget.blur())}
        />
        <span className="kbd">{shortcut} K</span>
      </label>
      <div className="nav">
        <button className="nav-row" onClick={onNewTask}>
          <span className="nav-ic round"><Plus size={14} strokeWidth={2} /></span>
          New chat
          <span className="kbd">{shortcut} N</span>
        </button>
        {voice && onChat ? (
          <button className="nav-row" onClick={onChat}>
            <span className="nav-ic"><MessageSquare size={16} strokeWidth={1.75} /></span>
            Chat mode
          </button>
        ) : (
          <button className="nav-row" onClick={onVoice}>
            <span className="nav-ic"><AudioLines size={16} strokeWidth={1.75} /></span>
            Voice mode
          </button>
        )}
        <button className="nav-row" onClick={onMemory}>
          <span className="nav-ic"><Brain size={16} strokeWidth={1.75} /></span>
          Memory
        </button>
      </div>
      <nav className="tasks scroll" aria-label="Tasks">
        {!searching && <ForYouSide ws={ws} onPicked={onPicked} />}
        {!ws.chats.length && <p className="side-empty">Your tasks will appear here.</p>}
        {!!ws.chats.length && !matches && searching && <p className="side-empty">No tasks match “{query}”.</p>}
        {(!searching || !!mine.length) && !!ws.chats.length && (
          <section className="side-section">
            {header(
              "tasks",
              "Tasks",
              mine.reduce((n, [, list]) => n + list.length, 0),
              <>
                {filed && (
                  <button className="ib side-section-add" aria-label="Edit categories" title="Edit categories" onClick={onCategories}>
                    <SlidersHorizontal size={13} />
                  </button>
                )}
                <button className="ib side-section-add" aria-label="New chat" title="New chat" onClick={onNewTask}>
                  <Plus size={13} />
                </button>
              </>,
            )}
            {open("tasks") &&
              (sectioned ? (
                <div className="cat-secs">{groups.map(group)}</div>
              ) : mine.length ? (
                mine.map(([label, list]) => (
                  <section key={label} className="side-day">
                    <div className="group">{label}</div>
                    <div className="list">{list.map((chat) => row(chat))}</div>
                  </section>
                ))
              ) : (
                <p className="side-empty">Tasks you start appear here.</p>
              ))}
          </section>
        )}
      </nav>
      <div className="me">
        <span className="avatar" aria-hidden="true">{(account || "p").slice(0, 1).toUpperCase()}</span>
        <span className="who">
          <b title={account}>{account || <span className="wordmark">penrose</span>}</b>
          <small>
            <span className={`sd ${phone.tone}`} />
            {phone.text}
          </small>
        </span>
        <button className="ib" aria-label="Settings" title="Settings" onClick={onSettings}>
          <Settings2 size={15} />
        </button>
      </div>
    </aside>
  );
});

export default Sidebar;
