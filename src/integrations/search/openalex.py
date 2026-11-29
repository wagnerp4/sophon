from __future__ import annotations

from integrations.search.http import fetch_json, search_contact, url_with_query
from integrations.search.protocol import SearchSource
from integrations.search.types import SearchHit

_ENDPOINT = "https://api.openalex.org/works"


class OpenAlexSource(SearchSource):
    name = "openalex"

    def search(self, query: str, limit: int) -> list[SearchHit]:
        payload = fetch_json(
            url_with_query(
                _ENDPOINT,
                {
                    "search": query,
                    "per-page": limit,
                    "mailto": search_contact() or None,
                },
            ),
            source=self.name,
        )
        rows = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            return []
        return parse_openalex_works(rows, limit=limit)


def parse_openalex_works(rows: list[object], *, limit: int) -> list[SearchHit]:
    hits: list[SearchHit] = []
    for row in rows[:limit]:
        if not isinstance(row, dict):
            continue
        openalex_id = str(row.get("id") or "").strip()
        doi = str(row.get("doi") or "").strip()
        url = doi or openalex_id
        extras: dict[str, str] = {}
        if doi:
            extras["doi"] = doi
        year = row.get("publication_year")
        if year is not None:
            extras["year"] = str(year)
        authors = _authorships(row.get("authorships"))
        if authors:
            extras["authors"] = authors
        if openalex_id:
            extras["id"] = openalex_id.rsplit("/", 1)[-1]
        extras.update(_impact(row))
        snippet = _abstract(row.get("abstract_inverted_index"))
        if url:
            hits.append(
                SearchHit(
                    title=str(row.get("title") or row.get("display_name") or "").strip()
                    or "(untitled)",
                    url=url,
                    snippet=snippet,
                    extras=extras,
                )
            )
    return hits


def _impact(row: dict) -> dict[str, str]:
    """Ranking signals: raw citations, field- and age-normalized impact, venue, open-access copy."""
    out: dict[str, str] = {}
    if isinstance(row.get("cited_by_count"), int):
        out["cited_by"] = str(row["cited_by_count"])
    if isinstance(row.get("fwci"), (int, float)):
        out["fwci"] = f"{row['fwci']:.2f}"  # 1.0 is the world average for the field and year
    location = row.get("primary_location")
    source = location.get("source") if isinstance(location, dict) else None
    if isinstance(source, dict) and source.get("display_name"):
        out["venue"] = str(source["display_name"]).strip()
    if row.get("type"):
        out["type"] = str(row["type"])
    access = row.get("open_access")
    if isinstance(access, dict) and access.get("oa_url"):
        out["oa"] = str(access["oa_url"])
    return out


def _authorships(rows: object) -> str:
    if not isinstance(rows, list):
        return ""
    names: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        author = row.get("author")
        if isinstance(author, dict):
            name = str(author.get("display_name") or "").strip()
            if name:
                names.append(name)
    return ", ".join(names)


def _abstract(index: object) -> str:
    if not isinstance(index, dict):
        return ""
    placed: list[tuple[int, str]] = []
    for word, locs in index.items():
        if not isinstance(locs, list):
            continue
        for loc in locs:
            try:
                placed.append((int(loc), str(word)))
            except (TypeError, ValueError):
                continue
    placed.sort()
    return " ".join(word for _, word in placed)[:800]


class OpenAlexVenuesSource(SearchSource):
    """Journals and conferences by name, with the numbers that stand in for an impact factor."""

    name = "venues"

    def search(self, query: str, limit: int) -> list[SearchHit]:
        url = url_with_query(
            "https://api.openalex.org/sources",
            {"search": query, "per-page": limit, "mailto": search_contact() or None},
        )
        payload = fetch_json(url, source=self.name)
        rows = payload.get("results") if isinstance(payload, dict) else None
        return parse_openalex_sources(rows, limit=limit) if isinstance(rows, list) else []


def parse_openalex_sources(rows: list[object], *, limit: int) -> list[SearchHit]:
    hits: list[SearchHit] = []
    for row in rows[:limit]:
        if not isinstance(row, dict) or not row.get("display_name"):
            continue
        stats = row.get("summary_stats") if isinstance(row.get("summary_stats"), dict) else {}
        extras = {"type": str(row.get("type") or ""), "works": str(row.get("works_count") or "")}
        if stats.get("h_index") is not None:
            extras["h_index"] = str(stats["h_index"])
        if stats.get("2yr_mean_citedness"):
            # Citations per paper over two years: the open stand-in for a journal impact factor.
            extras["citedness_2y"] = f"{stats['2yr_mean_citedness']:.2f}"
        url = str(row.get("homepage_url") or row.get("id") or "").strip()
        hits.append(SearchHit(title=str(row["display_name"]).strip(), url=url, snippet="", extras=extras))
    return hits


SOURCE = OpenAlexSource()
VENUES_SOURCE = OpenAlexVenuesSource()
