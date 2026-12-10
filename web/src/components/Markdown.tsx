import { memo, useMemo, type MouseEvent } from "react";
import { renderMarkdown } from "../lib/markdown";
import { navigate } from "../lib/router";

interface Props {
  text: string;
  cite?: boolean;
  className?: string;
  /** Resolve a wikilink target to a note id when the caller knows it (e.g. from the note's outgoing links). */
  resolve?: (target: string) => string | undefined;
  onCite?: (ref: string) => void;
}

/** Sanitized Markdown with working wikilinks and citation markers. */
export const Markdown = memo(function Markdown({ text, cite, className, resolve, onCite }: Props) {
  const html = useMemo(() => renderMarkdown(text, { cite }), [text, cite]);
  const onClick = (e: MouseEvent<HTMLDivElement>) => {
    const a = (e.target as HTMLElement).closest("a");
    if (!a || e.metaKey || e.ctrlKey || e.shiftKey) return;
    if (a.dataset.wikilink) {
      e.preventDefault();
      const id = resolve?.(a.dataset.wikilink);
      navigate(id ? `/notes/${encodeURIComponent(id)}` : `/notes?title=${encodeURIComponent(a.dataset.wikilink)}`);
    } else if (a.dataset.cite) {
      e.preventDefault();
      onCite?.(a.dataset.cite);
    } else if (a.getAttribute("href")?.startsWith("/")) {
      e.preventDefault();
      navigate(a.getAttribute("href")!);
    }
  };
  return <div className={"md " + (className ?? "")} onClick={onClick} dangerouslySetInnerHTML={{ __html: html }} />;
});
