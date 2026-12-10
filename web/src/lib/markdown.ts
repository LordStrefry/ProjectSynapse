import DOMPurify from "dompurify";
import { Marked } from "marked";

const escapeHtml = (s: string) =>
  s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]!);

// breaks: Obsidian shows single line breaks in reading view unless "strict line breaks" is turned on.
const md = new Marked({ gfm: true, breaks: true });

// Obsidian wikilinks: [[Target]], [[Target|shown text]], [[Target#Heading]]; embeds (![[...]]) render as links.
md.use({
  extensions: [
    {
      name: "wikilink",
      level: "inline",
      start(src: string) {
        const i = src.indexOf("[[");
        return i < 0 ? undefined : src[i - 1] === "!" ? i - 1 : i;
      },
      tokenizer(src: string) {
        const m = /^!?\[\[([^\]\n|]+?)(?:\|([^\]\n]+?))?\]\]/.exec(src);
        if (!m) return undefined;
        return { type: "wikilink", raw: m[0], target: m[1].trim(), alias: m[2]?.trim() };
      },
      renderer(token: any) {
        const target = String(token.target).split("#")[0].trim();
        const shown = token.alias || token.target;
        return `<a class="wikilink" data-wikilink="${escapeHtml(target)}" href="/notes?title=${encodeURIComponent(target)}">${escapeHtml(shown)}</a>`;
      },
    } as any,
  ],
});

/**
 * Obsidian conventions SYNAPSE writes, made readable: block ids (" ^c-1") are hidden, list relations
 * ("- causes:: [[X]]") get a relation chip, inline fields ("[status:: verified]") become small badges.
 * Fenced code is left untouched.
 */
// An inline field's value is escaped, except for wikilinks, which stay as written so they render as links.
function fieldValue(v: string): string {
  return v.split(/(\[\[[^\]\n]*\]\])/).map((part, i) => (i % 2 ? part : escapeHtml(part))).join("");
}

export function preprocess(text: string): string {
  let fence: string | null = null;
  return text
    .split("\n")
    .map((line) => {
      const f = /^\s*(```|~~~)/.exec(line);
      if (f) {
        if (fence === null) fence = f[1];
        else if (f[1] === fence) fence = null;
        return line;
      }
      if (fence !== null) return line;
      return line
        .replace(/\s\^[A-Za-z0-9-]+\s*$/, "")
        .replace(/^(\s*[-*+]\s+)([A-Za-z][\w-]*)::\s+/, (_m, lead: string, rel: string) =>
          `${lead}<span class="md-rel">${escapeHtml(rel.replace(/_/g, " "))}</span> `)
        .replace(/\[([A-Za-z][\w-]*)::\s*((?:\[\[[^\]\n]*\]\]|[^[\]\n])+)\]/g, (_m, k: string, v: string) =>
          `<span class="md-field" data-field="${escapeHtml(k)}">${escapeHtml(k.replace(/_/g, " "))}: ${fieldValue(v.trim())}</span>`);
    })
    .join("\n");
}

let hooked = false;
function hookPurifier(): void {
  if (hooked) return;
  hooked = true;
  DOMPurify.addHook("afterSanitizeAttributes", (node) => {
    if (node instanceof HTMLAnchorElement) {
      const href = node.getAttribute("href") ?? "";
      if (/^https?:\/\//i.test(href)) {
        node.setAttribute("target", "_blank");
        node.setAttribute("rel", "noopener noreferrer");
      }
    }
  });
}

export interface RenderOptions {
  /** Turn [1] / [N2] citation markers into links to the numbered sources and notes. */
  cite?: boolean;
}

const CITE = /\[(N?\d{1,3}(?:\s*,\s*N?\d{1,3})*)\]/g;
// A global regex carries lastIndex from one .test() call to the next, so testing uses a copy without the flag.
const HAS_CITE = new RegExp(CITE.source);

/** Markdown to sanitized HTML. Notes, sources and answers are untrusted: everything passes through DOMPurify. */
export function renderMarkdown(text: string, opts: RenderOptions = {}): string {
  hookPurifier();
  const raw = md.parse(preprocess(text ?? ""), { async: false }) as string;
  const clean = DOMPurify.sanitize(raw, { ADD_ATTR: ["target"], FORBID_TAGS: ["style", "form", "input", "button"] });
  const tpl = document.createElement("template");
  tpl.innerHTML = clean;
  callouts(tpl.content);
  if (opts.cite) citations(tpl.content);
  return tpl.innerHTML;
}

/** Obsidian callouts: a blockquote starting with "[!type] Optional title". The title runs to the end of that line. */
function callouts(root: DocumentFragment): void {
  root.querySelectorAll("blockquote").forEach((bq) => {
    const first = bq.querySelector(":scope > p");
    const lead = first?.firstChild;
    if (!first || !lead || lead.nodeType !== Node.TEXT_NODE) return;
    const m = /^\s*\[!([a-z][a-z-]*)\][+-]?[ \t]*/i.exec((lead as Text).data);
    if (!m) return;
    const kind = m[1].toLowerCase();
    (lead as Text).data = (lead as Text).data.slice(m[0].length);
    // Move everything up to the first line break into the title.
    const titleParts = document.createDocumentFragment();
    for (let node: ChildNode | null = first.firstChild; node; ) {
      const next: ChildNode | null = node.nextSibling;
      if (node.nodeName === "BR") { node.remove(); break; }
      if (node.nodeType === Node.TEXT_NODE) {
        const text = node as Text;
        const i = text.data.indexOf("\n");
        if (i >= 0) { titleParts.append(text.data.slice(0, i)); text.data = text.data.slice(i + 1); break; }
      }
      titleParts.append(node);
      node = next;
    }
    bq.classList.add("callout", `callout-${kind}`);
    const title = document.createElement("div");
    title.className = "callout-title";
    if (titleParts.textContent?.trim()) title.append(titleParts);
    else title.textContent = kind.charAt(0).toUpperCase() + kind.slice(1);
    if (!first.textContent?.trim() && !first.querySelector("img, a")) first.remove();
    bq.insertBefore(title, bq.firstChild);
  });
}

function citations(root: DocumentFragment): void {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
    acceptNode: (n) => ((n.parentElement?.closest("code, pre, a") ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT)),
  });
  const texts: Text[] = [];
  for (let n = walker.nextNode(); n; n = walker.nextNode()) if (HAS_CITE.test((n as Text).data)) texts.push(n as Text);
  for (const t of texts) {
    const frag = document.createDocumentFragment();
    let last = 0;
    t.data.replace(CITE, (m, inner: string, offset: number) => {
      frag.append(t.data.slice(last, offset));
      inner.split(/\s*,\s*/).forEach((ref, i) => {
        const a = document.createElement("a");
        a.className = ref.startsWith("N") ? "cite cite-note" : "cite";
        a.dataset.cite = ref;
        a.href = `#cite-${ref}`;
        a.textContent = ref;
        if (i) frag.append(" ");
        frag.append(a);
      });
      last = offset + m.length;
      return m;
    });
    frag.append(t.data.slice(last));
    t.replaceWith(frag);
  }
}

/** A search snippet (\u0002…\u0003 marks the matched words) as safe HTML with <mark>. */
export function snippetHtml(snippet: string): string {
  return escapeHtml(snippet ?? "").replace(/\u0002/g, "<mark>").replace(/\u0003/g, "</mark>").replace(/\n+/g, " · ");
}

export { escapeHtml };
