import { describe, expect, it } from "vitest";
import { escapeHtml, preprocess, renderMarkdown, snippetHtml } from "./markdown";

const dom = (html: string) => {
  const t = document.createElement("template");
  t.innerHTML = html;
  return t.content;
};

describe("renderMarkdown: untrusted content", () => {
  it("removes scripts, event handlers and javascript: links", () => {
    const html = renderMarkdown(
      '<script>alert(1)</script>\n\n<img src="x" onerror="alert(1)">\n\n[click](javascript:alert(1))\n\n' +
        '<a href="https://example.org" onclick="steal()">site</a>\n\n<iframe src="https://evil.example"></iframe>',
    );
    expect(html).not.toMatch(/<script|onerror|onclick|javascript:|<iframe/i);
  });

  it("drops forms and inline styles a document could use to imitate the interface", () => {
    const html = renderMarkdown('<form action="https://evil.example"><input name="code"><button>Pair</button></form>\n\n<style>body{display:none}</style>');
    expect(html).not.toMatch(/<form|<input|<button|<style/i);
  });

  it("opens web links in a new tab without giving the page access to SYNAPSE", () => {
    const a = dom(renderMarkdown("[WHO](https://www.who.int/)")).querySelector("a")!;
    expect(a.getAttribute("target")).toBe("_blank");
    expect(a.getAttribute("rel")).toBe("noopener noreferrer");
  });
});

describe("renderMarkdown: Obsidian syntax", () => {
  it("renders wikilinks, with an alias and a heading", () => {
    const links = [...dom(renderMarkdown("See [[Dengue Virus|dengue]] and [[Wolbachia#Mechanism]].")).querySelectorAll("a.wikilink")];
    expect(links.map((a) => [a.getAttribute("data-wikilink"), a.textContent])).toEqual([
      ["Dengue Virus", "dengue"],
      ["Wolbachia", "Wolbachia#Mechanism"],
    ]);
    expect(links[0].getAttribute("href")).toBe("/notes?title=Dengue%20Virus");
  });

  it("escapes wikilink text instead of creating elements from it", () => {
    const frag = dom(renderMarkdown("[[<img src=x onerror=alert(1)>]]"));
    expect(frag.querySelector("img")).toBeNull();
    expect([...frag.querySelectorAll("*")].some((el) => el.hasAttribute("onerror"))).toBe(false);
    expect(frag.querySelector("a.wikilink")!.textContent).toBe("<img src=x onerror=alert(1)>");
  });

  it("keeps a callout's own title and puts the rest in its body", () => {
    const frag = dom(renderMarkdown("> [!abstract] Summary\n> Non-neutralising antibodies increase viral entry."));
    const bq = frag.querySelector("blockquote")!;
    expect(bq.classList.contains("callout-abstract")).toBe(true);
    expect(bq.querySelector(".callout-title")!.textContent).toBe("Summary");
    expect(bq.querySelector("p")!.textContent!.trim()).toBe("Non-neutralising antibodies increase viral entry.");
  });

  it("titles a callout by its type when no title is given", () => {
    const frag = dom(renderMarkdown("> [!warning]\n> Preprint, not peer reviewed."));
    expect(frag.querySelector(".callout-title")!.textContent).toBe("Warning");
    expect(frag.querySelector("blockquote p")!.textContent!.trim()).toBe("Preprint, not peer reviewed.");
  });

  it("leaves an ordinary quote alone", () => {
    const frag = dom(renderMarkdown("> Just a quotation."));
    expect(frag.querySelector(".callout")).toBeNull();
  });

  it("shows relation lines as chips and hides block ids", () => {
    const out = preprocess("- causes:: [[Severe Dengue]]\nA claim. ^c-k3j9x2m1");
    expect(out).toContain('<span class="md-rel">causes</span> [[Severe Dengue]]');
    expect(out).not.toContain("^c-k3j9x2m1");
  });

  it("shows inline fields as badges, including ones whose value is a wikilink", () => {
    expect(preprocess("Claim [status:: source-supported]")).toContain('data-field="status">status: source-supported</span>');
    const frag = dom(renderMarkdown("Claim [sources:: [[Utarini 2021]]] done"));
    const field = frag.querySelector("span.md-field")!;
    expect(field.getAttribute("data-field")).toBe("sources");
    expect(field.textContent).toBe("sources: Utarini 2021");
    expect(field.querySelector("a.wikilink")!.getAttribute("data-wikilink")).toBe("Utarini 2021");
    expect(frag.textContent!.trim()).toBe("Claim sources: Utarini 2021 done");
  });

  it("escapes markup in inline field values", () => {
    const frag = dom(renderMarkdown("Claim [note:: <b onclick=x()>bold</b>]"));
    expect(frag.querySelector("span.md-field b")).toBeNull();
    expect(frag.querySelector("span.md-field")!.textContent).toBe("note: <b onclick=x()>bold</b>");
  });

  it("does not touch fenced code", () => {
    const code = "```\n- causes:: [[X]] ^id\n```";
    expect(preprocess(code)).toBe(code);
  });
});

describe("renderMarkdown: citations", () => {
  it("links source and note citations in every paragraph", () => {
    const frag = dom(renderMarkdown("Wolbachia reduced dengue incidence [1].\n\nThe effect varied by site [2, N3].\n\nShort [4].", { cite: true }));
    expect([...frag.querySelectorAll("a.cite")].map((a) => a.textContent)).toEqual(["1", "2", "N3", "4"]);
    expect(frag.querySelector('a[data-cite="N3"]')!.classList.contains("cite-note")).toBe(true);
  });

  it("links a citation at the start of a text that follows a long one", () => {
    // A regex with the global flag remembers where its last match ended; testing the next text must not start there.
    const text = "This first sentence is fairly long and it ends with a citation [1]. *[2] opens this emphasised sentence, which is long too.*";
    const frag = dom(renderMarkdown(text, { cite: true }));
    expect([...frag.querySelectorAll("a.cite")].map((a) => a.textContent)).toEqual(["1", "2"]);
  });

  it("leaves citation-like text in code and in links alone", () => {
    const frag = dom(renderMarkdown("Use `arr[1]` here and [see [2]](https://example.org).", { cite: true }));
    expect(frag.querySelectorAll("a.cite").length).toBe(0);
  });

  it("does nothing to citations unless asked", () => {
    expect(dom(renderMarkdown("A claim [1].")).querySelectorAll("a.cite").length).toBe(0);
  });
});

describe("snippetHtml and escapeHtml", () => {
  it("marks matched words and escapes everything else", () => {
    expect(snippetHtml("antibody-dependent \u0002<b>enhancement</b>\u0003")).toBe(
      "antibody-dependent <mark>&lt;b&gt;enhancement&lt;/b&gt;</mark>",
    );
  });

  it("escapes the five HTML-special characters", () => {
    expect(escapeHtml(`<a href="x" title='y'>&</a>`)).toBe("&lt;a href=&quot;x&quot; title=&#39;y&#39;&gt;&amp;&lt;/a&gt;");
  });
});
