import { useEffect, useMemo, useRef, useState } from "react";
import { get, qs } from "../lib/api";
import { useDebounced } from "../lib/hooks";
import { navigate } from "../lib/router";
import { Icon, type IconName } from "./Icon";
import { TypeBadge } from "./ui";

interface Item {
  key: string;
  icon: IconName;
  label: string;
  hint?: string;
  type?: string;
  run: () => void;
}

/** Ctrl/Cmd+K: jump anywhere, ask, research, create a note, or open a note by name. */
export function Palette({ open, onClose, onNewNote }: { open: boolean; onClose: () => void; onNewNote: (title?: string) => void }) {
  const [q, setQ] = useState("");
  const [sel, setSel] = useState(0);
  const [notes, setNotes] = useState<any[]>([]);
  const input = useRef<HTMLInputElement>(null);
  const dq = useDebounced(q.trim(), 160);

  useEffect(() => {
    if (open) {
      setQ("");
      setSel(0);
      setTimeout(() => input.current?.focus(), 0);
    }
  }, [open]);

  useEffect(() => {
    if (!open || dq.length < 2) {
      setNotes([]);
      return;
    }
    const ctl = new AbortController();
    get(`/api/search${qs({ q: dq, limit: 7 })}`, ctl.signal)
      .then((r) => setNotes(r.results ?? []))
      .catch(() => setNotes([]));
    return () => ctl.abort();
  }, [dq, open]);

  const items = useMemo<Item[]>(() => {
    const go = (path: string) => () => navigate(path);
    const text = q.trim();
    const list: Item[] = [];
    if (text) {
      list.push({ key: "ask", icon: "chat", label: `Ask: ${text}`, hint: "Enter", run: go(`/chat?q=${encodeURIComponent(text)}`) });
      list.push({ key: "research", icon: "beaker", label: `Research: ${text}`, hint: "searches scholarly sources",
        run: go(`/chat?q=${encodeURIComponent(text)}&research=1`) });
    }
    for (const n of notes) {
      list.push({ key: "n" + n.id, icon: "notes", label: n.title, type: n.type, run: go(`/notes/${encodeURIComponent(n.id)}`) });
    }
    const commands: Item[] = [
      { key: "home", icon: "home", label: "Command center", run: go("/") },
      { key: "chat", icon: "chat", label: "New conversation", run: go("/chat") },
      { key: "notes", icon: "notes", label: "Browse notes", run: go("/notes") },
      { key: "new", icon: "plus", label: text ? `New note: ${text}` : "New note", run: () => onNewNote(text || undefined) },
      { key: "graph", icon: "graph", label: "Knowledge graph", run: go("/graph") },
      { key: "queue", icon: "beaker", label: "Research queue", run: go("/research") },
      { key: "curricula", icon: "book", label: "Curricula: coverage and learning plans", run: go("/curricula") },
      { key: "review", icon: "check", label: "Review center: things to check", run: go("/review") },
      { key: "discover", icon: "discover", label: "Discoveries", run: go("/discover") },
      { key: "upload", icon: "upload", label: "Add a document or web page", run: go("/ingest") },
      { key: "settings", icon: "settings", label: "Settings, devices and backups", run: go("/settings") },
      { key: "pair", icon: "phone", label: "Pair a phone", run: go("/settings#devices") },
    ];
    const t = text.toLowerCase();
    list.push(...commands.filter((c) => !t || c.label.toLowerCase().includes(t)));
    return list;
  }, [q, notes, onNewNote]);

  useEffect(() => setSel(0), [items.length]);
  if (!open) return null;

  const run = (i: Item) => {
    onClose();
    i.run();
  };
  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setSel((s) => Math.min(items.length - 1, s + 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setSel((s) => Math.max(0, s - 1));
    } else if (e.key === "Enter" && items[sel]) {
      e.preventDefault();
      run(items[sel]);
    } else if (e.key === "Escape") onClose();
  };

  return (
    <div className="modal-backdrop palette-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="palette" role="dialog" aria-modal="true" aria-label="Command palette">
        <div className="palette-input">
          <Icon name="search" />
          <input
            ref={input}
            value={q}
            onChange={(e) => setQ(e.target.value)}
            onKeyDown={onKey}
            placeholder="Ask anything, find a note, or jump to…"
            aria-label="Command"
            role="combobox"
            aria-expanded="true"
            aria-controls="palette-list"
            aria-activedescendant={items[sel] ? "pal-" + items[sel].key : undefined}
          />
          <kbd>Esc</kbd>
        </div>
        <ul className="palette-list" id="palette-list" role="listbox">
          {items.map((it, i) => (
            <li
              key={it.key}
              id={"pal-" + it.key}
              role="option"
              aria-selected={i === sel}
              className={i === sel ? "active" : ""}
              onMouseEnter={() => setSel(i)}
              onMouseDown={(e) => {
                e.preventDefault();
                run(it);
              }}
            >
              <Icon name={it.icon} />
              <span className="pal-label">{it.label}</span>
              {it.type && <TypeBadge type={it.type} />}
              {it.hint && <span className="pal-hint">{it.hint}</span>}
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
