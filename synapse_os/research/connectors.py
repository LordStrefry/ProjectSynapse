"""Connectors to free, publicly documented research sources.

Each connector turns a service's documented response format into :class:`SourceRecord` objects. All
requests go through :class:`PoliteClient` (rate limits, cache, transmission log). Optional API keys are
read from the secret store and never logged.

Endpoints:
  Europe PMC       https://www.ebi.ac.uk/europepmc/webservices/rest/search
  PubMed           https://eutils.ncbi.nlm.nih.gov/entrez/eutils/{esearch,efetch}.fcgi
  OpenAlex         https://api.openalex.org/works            (free API key required since 2026)
  Crossref         https://api.crossref.org/works and /journals/{issn}/works
  arXiv            https://export.arxiv.org/api/query
  Semantic Scholar https://api.semanticscholar.org/graph/v1/paper/search
  ClinicalTrials   https://clinicaltrials.gov/api/v2/studies
  Wikipedia        https://en.wikipedia.org/w/rest.php/v1/search/page + /api/rest_v1/page/summary
  openFDA          https://api.fda.gov/drug/label.json
  SearXNG          your own instance (general web search), optional
"""

from __future__ import annotations

import re
from html import unescape
from typing import Callable

from defusedxml import ElementTree as SafeET

from ..util import iso, utcnow
from .http import PoliteClient
from .journals import FILLER, matches_topic, topic_terms
from .models import SourceRecord, clean_doi

ATOM = "{http://www.w3.org/2005/Atom}"
ARXIV_NS = "{http://arxiv.org/schemas/atom}"


def _text(value) -> str:
    if value is None:
        return ""
    text = re.sub(r"<[^>]+>", " ", unescape(str(value)))
    return re.sub(r"\s+", " ", text).strip()


def _date(value: str) -> str:
    value = (value or "")[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError(f"since must be a date (YYYY-MM-DD), not {value!r}")
    return value


def _year(value) -> int | None:
    m = re.search(r"\b(1[5-9]\d\d|20\d\d|21\d\d)\b", str(value or ""))
    return int(m.group(1)) if m else None


class Connector:
    key = ""
    label = ""
    kinds = ("article",)
    needs_secret: str | None = None

    def __init__(self, client: PoliteClient, config, secret: Callable[[str], str | None]):
        self.client = client
        self.config = config
        self.secret = secret

    def available(self) -> tuple[bool, str]:
        return True, "ready"

    def search(self, query: str, limit: int = 8) -> list[SourceRecord]:
        raise NotImplementedError

    def _stamp(self, records: list[SourceRecord]) -> list[SourceRecord]:
        now = iso()
        for r in records:
            r.retrieved = now
        return records


# ---------------------------------------------------------------------------------------------- Europe PMC
class EuropePMC(Connector):
    key, label = "europepmc", "Europe PMC"
    BASE = "https://www.ebi.ac.uk/europepmc/webservices/rest"

    def search(self, query: str, limit: int = 8) -> list[SourceRecord]:
        data = self.client.get_json(f"{self.BASE}/search", params={
            "query": query, "format": "json", "resultType": "core", "pageSize": limit, "sort": "RELEVANCE"},
            purpose="literature search", summary=query)
        return self._stamp([self.parse(item) for item in data.get("resultList", {}).get("result", [])])

    MONITOR_FILLER = FILLER

    @classmethod
    def title_abstract_query(cls, topic: str) -> str:
        """A topic as a title-and-abstract search: a phrase for short topics, all words for longer ones.

        Searching the full text (the default) matches any article that mentions the words anywhere, which for
        monitoring brings in unrelated papers."""
        words = [w for w in re.findall(r"[\w\-']+", topic) if w.lower() not in cls.MONITOR_FILLER]
        if not words:
            return topic
        if len(words) <= 3:
            return 'TITLE_ABS:"' + " ".join(words) + '"'
        return " AND ".join(f"TITLE_ABS:{w}" for w in words[:8])

    def search_recent(self, query: str, since: str, limit: int = 25, *,
                      issns: tuple[str, ...] | list[str] = ()) -> list[SourceRecord]:
        """Records on ``query`` (in title or abstract) first published on or after ``since`` (YYYY-MM-DD).

        With ``issns``, only records from those journals; the topic may then be empty (every new record)."""
        since = _date(since)
        today = utcnow().date().isoformat()
        clauses = []
        if not issns or topic_terms(query):
            clauses.append(f"({self.title_abstract_query(query)})")
        if issns:
            clauses.append("(" + " OR ".join(f'ISSN:"{i}"' for i in issns) + ")")
        clauses.append(f"FIRST_PDATE:[{since} TO {today}]")
        data = self.client.get_json(f"{self.BASE}/search", params={
            "query": " AND ".join(clauses), "format": "json", "resultType": "core",
            "pageSize": max(1, min(limit, 100)), "sort": "P_PDATE_D desc"},
            purpose="publication monitoring", summary=f"{query or 'all new records'} (since {since})", ttl_hours=6,
            timeout=max(90.0, float(self.config.research.timeout_seconds)))  # date-sorted searches can be slow
        return self._stamp([self.parse(item) for item in data.get("resultList", {}).get("result", [])])

    @staticmethod
    def parse(item: dict) -> SourceRecord:
        authors = [a.get("fullName") or " ".join(filter(None, [a.get("firstName"), a.get("lastName")]))
                   for a in (item.get("authorList") or {}).get("author", [])]
        if not authors and item.get("authorString"):
            authors = [a.strip() for a in item["authorString"].rstrip(".").split(",") if a.strip()]
        pub_types = (item.get("pubTypeList") or {}).get("pubType", [])
        if isinstance(pub_types, str):
            pub_types = [pub_types]
        journal = ((item.get("journalInfo") or {}).get("journal") or {}).get("title") or item.get("bookOrReportDetails", {}).get("publisher")
        is_preprint = item.get("source") == "PPR"
        oa_url = None
        for link in (item.get("fullTextUrlList") or {}).get("fullTextUrl", []):
            if link.get("availabilityCode") in ("OA", "F") and link.get("url"):
                oa_url = link["url"]
                break
        keywords = (item.get("keywordList") or {}).get("keyword", [])
        mesh = [m.get("descriptorName") for m in (item.get("meshHeadingList") or {}).get("meshHeading", []) if m.get("descriptorName")]
        return SourceRecord(
            title=_text(item.get("title")), provider="europepmc", kind="preprint" if is_preprint else "article",
            authors=[a for a in authors if a], year=_year(item.get("pubYear") or item.get("firstPublicationDate")),
            published=item.get("firstPublicationDate"), venue=journal, doi=item.get("doi"), pmid=item.get("pmid"),
            pmcid=item.get("pmcid"), abstract=_text(item.get("abstractText")) or None,
            publication_types=list(pub_types), keywords=list(keywords) + mesh,
            open_access=item.get("isOpenAccess") == "Y", oa_url=oa_url,
            cited_by=item.get("citedByCount"), peer_reviewed=False if is_preprint else None,
            url=f"https://europepmc.org/article/{item.get('source', 'MED')}/{item.get('id')}" if item.get("id") else None,
            language=item.get("language"),
        )

    def full_text(self, pmcid: str) -> dict | None:
        """Open-access full text (JATS XML) split into named sections. Returns None if unavailable."""
        resp = self.client.get(f"{self.BASE}/{pmcid}/fullTextXML", purpose="open-access full text", summary=pmcid)
        root = SafeET.fromstring(resp.body)
        sections = {}
        for sec in root.iter("sec"):
            title_el = sec.find("title")
            title = _text("".join(title_el.itertext())) if title_el is not None else "Section"
            paras = [_text("".join(p.itertext())) for p in sec.findall("p")]
            if paras:
                sections.setdefault(title, []).extend(paras)
        return {k: "\n\n".join(v) for k, v in sections.items()} or None


# ---------------------------------------------------------------------------------------------- PubMed
class PubMed(Connector):
    key, label = "pubmed", "PubMed (NCBI E-utilities)"
    BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"

    def _params(self, extra: dict) -> tuple[dict, tuple]:
        params = dict(extra)
        params["tool"] = "synapse"
        email = self.config.privacy.contact_email.strip()
        if email:
            params["email"] = email
        key = self.secret(self.config.research.ncbi_api_key_secret)
        if key:
            params["api_key"] = key
            return params, ("api_key",)
        return params, ()

    def search(self, query: str, limit: int = 8) -> list[SourceRecord]:
        params, secret = self._params({"db": "pubmed", "term": query, "retmode": "json", "retmax": limit, "sort": "relevance"})
        ids = self.client.get_json(f"{self.BASE}/esearch.fcgi", params=params, purpose="literature search",
                                   summary=query, secret_params=secret,
                                   interval=0.11 if secret else None).get("esearchresult", {}).get("idlist", [])
        return self.fetch(ids)

    def fetch(self, pmids: list[str]) -> list[SourceRecord]:
        if not pmids:
            return []
        params, secret = self._params({"db": "pubmed", "id": ",".join(pmids), "retmode": "xml"})
        resp = self.client.get(f"{self.BASE}/efetch.fcgi", params=params, purpose="literature metadata",
                               summary=",".join(pmids)[:200], secret_params=secret, interval=0.11 if secret else None)
        return self._stamp(self.parse_xml(resp.body))

    @staticmethod
    def parse_xml(body: bytes) -> list[SourceRecord]:
        root = SafeET.fromstring(body)
        out = []
        for art in root.iter("PubmedArticle"):
            cit = art.find("MedlineCitation")
            if cit is None:
                continue
            article = cit.find("Article")
            if article is None:
                continue
            title = _text("".join(article.find("ArticleTitle").itertext())) if article.find("ArticleTitle") is not None else ""
            abstract_parts = []
            for node in article.findall("Abstract/AbstractText"):
                label = node.get("Label")
                text = _text("".join(node.itertext()))
                abstract_parts.append(f"{label}: {text}" if label else text)
            authors = []
            for a in article.findall("AuthorList/Author"):
                if a.find("CollectiveName") is not None:
                    authors.append(_text(a.find("CollectiveName").text))
                else:
                    last = a.findtext("LastName") or ""
                    fore = a.findtext("ForeName") or a.findtext("Initials") or ""
                    if last:
                        authors.append(f"{fore} {last}".strip())
            journal = article.findtext("Journal/Title")
            year = _year(article.findtext("Journal/JournalIssue/PubDate/Year") or
                         article.findtext("Journal/JournalIssue/PubDate/MedlineDate"))
            ids = {i.get("IdType"): (i.text or "").strip() for i in art.findall("PubmedData/ArticleIdList/ArticleId")}
            types = [t.text for t in article.findall("PublicationTypeList/PublicationType") if t.text]
            mesh = [m.findtext("DescriptorName") for m in cit.findall("MeshHeadingList/MeshHeading") if m.findtext("DescriptorName")]
            pmid = cit.findtext("PMID")
            out.append(SourceRecord(
                title=title, provider="pubmed", authors=authors, year=year, venue=journal, doi=ids.get("doi"),
                pmid=pmid, pmcid=ids.get("pmc"), abstract=" ".join(abstract_parts) or None, publication_types=types,
                keywords=mesh, url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else None,
                language=article.findtext("Language"),
            ))
        return out


# ---------------------------------------------------------------------------------------------- OpenAlex
def reconstruct_abstract(inverted: dict | None) -> str | None:
    if not inverted:
        return None
    positions = []
    for word, idxs in inverted.items():
        for i in idxs:
            positions.append((i, word))
    return " ".join(w for _, w in sorted(positions)) or None


class OpenAlex(Connector):
    key, label = "openalex", "OpenAlex"
    BASE = "https://api.openalex.org"

    def available(self) -> tuple[bool, str]:
        if self.secret(self.config.research.openalex_api_key_secret):
            return True, "ready (API key stored)"
        return True, "works without a key on a very small daily allowance; add a free key for regular use"

    def search(self, query: str, limit: int = 8) -> list[SourceRecord]:
        params = {"search": query, "per_page": limit}
        secret = ()
        key = self.secret(self.config.research.openalex_api_key_secret)
        if key:
            params["api_key"] = key
            secret = ("api_key",)
        data = self.client.get_json(f"{self.BASE}/works", params=params, purpose="literature search",
                                    summary=query, secret_params=secret)
        return self._stamp([self.parse(w) for w in data.get("results", [])])

    @staticmethod
    def parse(w: dict) -> SourceRecord:
        ids = w.get("ids") or {}
        loc = w.get("primary_location") or {}
        source = loc.get("source") or {}
        wtype = (w.get("type") or "").lower()
        is_preprint = wtype in ("preprint", "posted-content") or source.get("type") == "repository" and wtype != "article"
        oa = w.get("open_access") or {}
        return SourceRecord(
            title=_text(w.get("title") or w.get("display_name")), provider="openalex",
            kind="preprint" if is_preprint else ("book" if wtype in ("book", "book-chapter") else "article"),
            authors=[(a.get("author") or {}).get("display_name") for a in w.get("authorships", []) if (a.get("author") or {}).get("display_name")],
            year=w.get("publication_year"), published=w.get("publication_date"), venue=source.get("display_name"),
            doi=w.get("doi"), pmid=ids.get("pmid"), pmcid=ids.get("pmcid"), abstract=reconstruct_abstract(w.get("abstract_inverted_index")),
            publication_types=[wtype] if wtype else [], open_access=oa.get("is_oa"), oa_url=oa.get("oa_url"),
            cited_by=w.get("cited_by_count"), url=w.get("id"), language=w.get("language"),
            peer_reviewed=False if is_preprint else None, extra={"is_retracted": bool(w.get("is_retracted"))},
        )


# ---------------------------------------------------------------------------------------------- Crossref
class Crossref(Connector):
    key, label = "crossref", "Crossref"
    BASE = "https://api.crossref.org"

    def search(self, query: str, limit: int = 8) -> list[SourceRecord]:
        data = self.client.get_json(f"{self.BASE}/works", params={"query.bibliographic": query, "rows": limit},
                                    purpose="literature search", summary=query)
        return self._stamp([self.parse(i) for i in data.get("message", {}).get("items", [])])

    def lookup(self, doi: str) -> SourceRecord | None:
        from .http import SourceHTTPError

        try:
            data = self.client.get_json(f"{self.BASE}/works/{doi}", purpose="citation verification", summary=doi)
        except SourceHTTPError as exc:
            if exc.status == 404:
                return None
            raise
        return self.parse(data.get("message", {}))

    SELECT = ("DOI,title,author,issued,published,type,container-title,abstract,URL,is-referenced-by-count,"
              "updated-by")

    def search_recent(self, query: str, since: str, *, issn: str, limit: int = 40) -> list[SourceRecord]:
        """Journal articles in the journal ``issn`` published on or after ``since``, on ``query`` if it has words.

        Crossref matches loosely, so its results are kept only when the title (or the abstract, where the
        publisher deposited one) contains the topic the way a title-and-abstract search would."""
        since = _date(since)
        if not re.fullmatch(r"\d{4}-\d{3}[\dX]", issn or ""):
            raise ValueError(f"not an ISSN: {issn!r}")
        today = utcnow().date().isoformat()
        terms = topic_terms(query)
        params = {"filter": f"from-pub-date:{since},until-pub-date:{today},type:journal-article",
                  "rows": max(1, min(limit, 100)), "select": self.SELECT}
        if terms:
            params["query.bibliographic"] = " ".join(terms)
        else:
            params.update(sort="published", order="desc")
        data = self.client.get_json(f"{self.BASE}/journals/{issn}/works", params=params,
                                    purpose="publication monitoring",
                                    summary=f"{query or 'all new articles'} in {issn} (since {since})", ttl_hours=6,
                                    timeout=max(45.0, float(self.config.research.timeout_seconds)))
        records = [self.parse(i) for i in data.get("message", {}).get("items", [])]
        if terms:
            records = [r for r in records if matches_topic(r.title, r.abstract, query)]
        return self._stamp(records)

    @staticmethod
    def parse(item: dict) -> SourceRecord:
        title = (item.get("title") or [""])[0]
        authors = []
        for a in item.get("author", []):
            name = " ".join(filter(None, [a.get("given"), a.get("family")])) or a.get("name")
            if name:
                authors.append(name)
        parts = ((item.get("issued") or item.get("published") or {}).get("date-parts") or [[None]])[0]
        ctype = (item.get("type") or "").lower()
        is_preprint = ctype == "posted-content" and (item.get("subtype") in (None, "preprint"))
        retracted = any((u.get("type") or "").lower() == "retraction" for u in item.get("updated-by", []) or [])
        published = "-".join(f"{p:02d}" if i else str(p) for i, p in enumerate(parts) if p) if parts and parts[0] else None
        return SourceRecord(
            title=_text(title), provider="crossref", kind="preprint" if is_preprint else ("book" if "book" in ctype else "article"),
            authors=authors, year=parts[0] if parts else None, published=published,
            venue=(item.get("container-title") or [None])[0], doi=item.get("DOI"), abstract=_text(item.get("abstract")) or None,
            publication_types=[ctype] if ctype else [], cited_by=item.get("is-referenced-by-count"), url=item.get("URL"),
            peer_reviewed=False if is_preprint else None, language=item.get("language"),
            extra={"is_retracted": retracted},
        )


# ---------------------------------------------------------------------------------------------- arXiv
class ArXiv(Connector):
    key, label = "arxiv", "arXiv"
    kinds = ("preprint",)
    BASE = "https://export.arxiv.org/api/query"

    def search(self, query: str, limit: int = 8) -> list[SourceRecord]:
        terms = " AND ".join(f"all:{t}" for t in re.findall(r"[\w\-]+", query)[:8]) or "all:" + query
        resp = self.client.get(self.BASE, params={"search_query": terms, "start": 0, "max_results": limit,
                                                  "sortBy": "relevance"}, purpose="preprint search", summary=query)
        return self._stamp(self.parse_atom(resp.body))

    def lookup(self, arxiv_id: str) -> SourceRecord | None:
        resp = self.client.get(self.BASE, params={"id_list": arxiv_id}, purpose="citation verification", summary=arxiv_id)
        records = [r for r in self.parse_atom(resp.body) if r.title and r.title.lower() != "error"]
        return records[0] if records else None

    @staticmethod
    def parse_atom(body: bytes) -> list[SourceRecord]:
        root = SafeET.fromstring(body)
        out = []
        for entry in root.findall(f"{ATOM}entry"):
            abs_url = (entry.findtext(f"{ATOM}id") or "").strip()
            journal_ref = entry.findtext(f"{ARXIV_NS}journal_ref")
            primary = entry.find(f"{ARXIV_NS}primary_category")
            out.append(SourceRecord(
                title=_text(entry.findtext(f"{ATOM}title")), provider="arxiv", kind="preprint",
                authors=[_text(a.findtext(f"{ATOM}name")) for a in entry.findall(f"{ATOM}author")],
                year=_year(entry.findtext(f"{ATOM}published")), published=(entry.findtext(f"{ATOM}published") or "")[:10] or None,
                venue=journal_ref or "arXiv", doi=entry.findtext(f"{ARXIV_NS}doi"), arxiv=abs_url.rsplit("/abs/", 1)[-1] if "/abs/" in abs_url else None,
                abstract=_text(entry.findtext(f"{ATOM}summary")) or None, url=abs_url or None, open_access=True,
                oa_url=abs_url.replace("/abs/", "/pdf/") if abs_url else None, peer_reviewed=bool(journal_ref) or False,
                keywords=[primary.get("term")] if primary is not None and primary.get("term") else [],
                publication_types=["preprint"],
            ))
        return out


# ---------------------------------------------------------------------------------------------- Semantic Scholar
class SemanticScholar(Connector):
    key, label = "semanticscholar", "Semantic Scholar"
    BASE = "https://api.semanticscholar.org/graph/v1"
    FIELDS = "title,abstract,year,venue,authors,externalIds,citationCount,isOpenAccess,openAccessPdf,publicationTypes,publicationDate,tldr"

    def search(self, query: str, limit: int = 8) -> list[SourceRecord]:
        headers = {}
        key = self.secret(self.config.research.semantic_scholar_api_key_secret)
        if key:
            headers["x-api-key"] = key
        data = self.client.get_json(f"{self.BASE}/paper/search", params={"query": query, "limit": limit, "fields": self.FIELDS},
                                    headers=headers, purpose="literature search", summary=query)
        return self._stamp([self.parse(p) for p in data.get("data", []) or []])

    @staticmethod
    def parse(p: dict) -> SourceRecord:
        ext = p.get("externalIds") or {}
        types = p.get("publicationTypes") or []
        abstract = p.get("abstract") or ((p.get("tldr") or {}).get("text") if p.get("tldr") else None)
        is_preprint = (not p.get("venue") and ext.get("ArXiv")) or (p.get("venue") or "").lower() in ("arxiv", "biorxiv", "medrxiv")
        return SourceRecord(
            title=_text(p.get("title")), provider="semanticscholar", kind="preprint" if is_preprint else "article",
            authors=[a.get("name") for a in p.get("authors", []) if a.get("name")], year=p.get("year"),
            published=p.get("publicationDate"), venue=p.get("venue") or None, doi=ext.get("DOI"), pmid=ext.get("PubMed"),
            pmcid=ext.get("PubMedCentral"), arxiv=ext.get("ArXiv"), abstract=_text(abstract) or None,
            publication_types=list(types), cited_by=p.get("citationCount"), open_access=p.get("isOpenAccess"),
            oa_url=(p.get("openAccessPdf") or {}).get("url"), url=f"https://www.semanticscholar.org/paper/{p.get('paperId')}" if p.get("paperId") else None,
            peer_reviewed=False if is_preprint else None,
        )


# ---------------------------------------------------------------------------------------------- ClinicalTrials.gov
class ClinicalTrials(Connector):
    key, label = "clinicaltrials", "ClinicalTrials.gov"
    kinds = ("trial",)
    BASE = "https://clinicaltrials.gov/api/v2/studies"

    def search(self, query: str, limit: int = 8) -> list[SourceRecord]:
        data = self.client.get_json(self.BASE, params={"query.term": query, "pageSize": limit, "format": "json"},
                                    purpose="trial registry search", summary=query)
        return self._stamp([self.parse(s) for s in data.get("studies", [])])

    def lookup(self, nct: str) -> SourceRecord | None:
        from .http import SourceHTTPError

        try:
            return self.parse(self.client.get_json(f"{self.BASE}/{nct}", params={"format": "json"},
                                                   purpose="citation verification", summary=nct))
        except SourceHTTPError as exc:
            if exc.status == 404:
                return None
            raise

    @staticmethod
    def parse(study: dict) -> SourceRecord:
        proto = study.get("protocolSection") or {}
        ident = proto.get("identificationModule") or {}
        status = proto.get("statusModule") or {}
        design = proto.get("designModule") or {}
        info = design.get("designInfo") or {}
        desc = proto.get("descriptionModule") or {}
        sponsor = ((proto.get("sponsorCollaboratorsModule") or {}).get("leadSponsor") or {}).get("name")
        conditions = (proto.get("conditionsModule") or {}).get("conditions") or []
        start = (status.get("startDateStruct") or {}).get("date")
        nct = ident.get("nctId")
        return SourceRecord(
            title=_text(ident.get("officialTitle") or ident.get("briefTitle")), provider="clinicaltrials", kind="trial",
            authors=[sponsor] if sponsor else [], year=_year(start), published=start, venue="ClinicalTrials.gov",
            nct=nct, url=f"https://clinicaltrials.gov/study/{nct}" if nct else None,
            abstract=_text(desc.get("briefSummary")) or None, keywords=list(conditions),
            publication_types=[(design.get("studyType") or "").lower()] + [p.lower() for p in design.get("phases") or []],
            extra={"overall_status": status.get("overallStatus"), "has_results": bool(study.get("hasResults")),
                   "randomized": (info.get("allocation") or "").upper() == "RANDOMIZED",
                   "study_type": design.get("studyType"), "phases": design.get("phases") or []},
        )


# ---------------------------------------------------------------------------------------------- Wikipedia
class Wikipedia(Connector):
    key, label = "wikipedia", "Wikipedia"
    kinds = ("reference",)

    def search(self, query: str, limit: int = 3) -> list[SourceRecord]:
        data = self.client.get_json("https://en.wikipedia.org/w/rest.php/v1/search/page",
                                    params={"q": query, "limit": min(limit, 5)}, purpose="background reference", summary=query)
        out = []
        for page in data.get("pages", [])[:limit]:
            key = page.get("key")
            if not key:
                continue
            try:
                summary = self.client.get_json(f"https://en.wikipedia.org/api/rest_v1/page/summary/{key}",
                                               purpose="background reference", summary=key)
            except Exception:  # noqa: BLE001 - the search hit alone is still useful
                summary = {}
            out.append(SourceRecord(
                title=page.get("title") or key, provider="wikipedia", kind="reference", authors=["Wikipedia contributors"],
                year=_year(summary.get("timestamp")), published=(summary.get("timestamp") or "")[:10] or None,
                venue="Wikipedia", abstract=_text(summary.get("extract") or page.get("excerpt")) or None,
                url=((summary.get("content_urls") or {}).get("desktop") or {}).get("page") or f"https://en.wikipedia.org/wiki/{key}",
                peer_reviewed=False,
            ))
        return self._stamp(out)


# ---------------------------------------------------------------------------------------------- openFDA
class OpenFDA(Connector):
    key, label = "openfda", "openFDA drug labels"
    kinds = ("guideline",)

    def search(self, query: str, limit: int = 3) -> list[SourceRecord]:
        terms = " AND ".join(f'"{t}"' for t in re.findall(r"[\w\-]+", query)[:4])
        data = self.client.get_json("https://api.fda.gov/drug/label.json", params={"search": terms, "limit": min(limit, 5)},
                                    purpose="drug label search", summary=query)
        out = []
        for item in data.get("results", []):
            ofda = item.get("openfda") or {}
            name = ", ".join((ofda.get("brand_name") or ofda.get("generic_name") or ["Drug label"])[:2])
            sections = [f"{k.replace('_', ' ').title()}: {_text(' '.join(item[k]))}"
                        for k in ("indications_and_usage", "mechanism_of_action", "warnings", "adverse_reactions") if item.get(k)]
            out.append(SourceRecord(
                title=f"FDA drug label: {name}", provider="openfda", kind="guideline", authors=[(ofda.get("manufacturer_name") or ["FDA"])[0]],
                year=_year(item.get("effective_time")), venue="U.S. Food and Drug Administration",
                abstract=" ".join(sections)[:3000] or None,
                url=f"https://api.fda.gov/drug/label.json?search=id:{item.get('id')}" if item.get("id") else None,
            ))
        return self._stamp(out)


# ---------------------------------------------------------------------------------------------- SearXNG (web)
class SearXNG(Connector):
    key, label = "searxng", "Web search (your SearXNG instance)"
    kinds = ("web",)

    def available(self) -> tuple[bool, str]:
        if not self.config.research.searxng_url:
            return False, "set research.searxng_url to a SearXNG instance you run (free, self-hosted)"
        return True, "ready"

    def search(self, query: str, limit: int = 6) -> list[SourceRecord]:
        base = self.config.research.searxng_url.rstrip("/")
        data = self.client.get_json(f"{base}/search", params={"q": query, "format": "json"}, purpose="web search", summary=query)
        out = []
        for r in data.get("results", [])[:limit]:
            url = r.get("url")
            if not url:
                continue
            host = re.sub(r"^www\.", "", re.sub(r"^https?://", "", url).split("/")[0])
            gov = bool(re.search(r"\.(gov|mil)$|(^|\.)who\.int$|(^|\.)europa\.eu$", host))
            out.append(SourceRecord(
                title=_text(r.get("title")) or url, provider="searxng", kind="guideline" if gov else "web", authors=[host],
                year=_year(r.get("publishedDate")), published=r.get("publishedDate"), venue=host,
                abstract=_text(r.get("content")) or None, url=url, doi=clean_doi(url) if "doi.org/" in url else None,
            ))
        return self._stamp(out)


CONNECTORS = {c.key: c for c in (EuropePMC, PubMed, OpenAlex, Crossref, ArXiv, SemanticScholar, ClinicalTrials,
                                 Wikipedia, OpenFDA, SearXNG)}
