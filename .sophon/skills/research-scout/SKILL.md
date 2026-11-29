---
name: research-scout
description: Find and rank the most relevant papers and open-source code for a research problem by spawning read-only research subagents, one per facet. Use for a literature search, related work, a survey of approaches, state of the art, or "find papers on X". Checks the local Zotero library first.
license: MIT
metadata:
  author: sophon
  version: "1.0"
---

# Research scout

Turns one research problem into a ranked reading list with code links. The parent session plans and ranks. Research subagents do the searching, one facet each, so the search results never fill the parent's context.

## What is available

| Need | Tool | Notes |
| --- | --- | --- |
| Papers with impact numbers | `web_search source=openalex` | Returns `cited_by`, `fwci`, `venue`, `type`, `oa` per hit. Covers IEEE, ACM, Springer, Elsevier and arXiv metadata. Use this as the backbone. |
| Venue quality | `web_search source=venues` | Journal or conference by name: `h_index`, `citedness_2y` (the open stand-in for an impact factor; often empty for conferences). |
| Preprints | `arxiv_search`, `arxiv_get_paper` | Newest work, abstract and PDF link. No citation numbers. |
| Second opinion on citations | `web_search source=semanticscholar` | Adds `influential`. Often rate-limited without a key; skip it when it errors. |
| Code | `web_search source=github`, `github_repo` | Repositories by paper title or method name. |
| What the user already has | `zotero_search`, `zotero_read` | Local library. `zotero_read` with `include_pdf_text` gives a PDF excerpt, the only full text available here. |

Sophon does not log in to publisher sites and has no page fetcher. IEEE Xplore, ACM DL and other paywalled databases are covered through OpenAlex metadata. Full text comes from an open-access link (`oa`), from arXiv, or from the user's Zotero, which they fill through their own institutional access. Never ask for or pass on a university password.

## Before spawning

1. The `subagent` tool exists only in agent mode. If it is missing, ask the user to run `/mode agent`.
2. Check Zotero with `zotero_metrics`. If the Zotero tools are missing or return an error, tell the user the setup and ask whether to continue without the library check:
   - Start Zotero and enable Settings, Advanced, "Allow other applications on this computer to communicate with Zotero".
   - Or set `SOPHON_ZOTERO_DB_PATH` to `zotero.sqlite` in `.env`, then restart chat. `/zotero-status` shows the result.
3. Restate the problem in one sentence and split it into 3 to 5 facets that do not overlap. Write 2 or 3 short query phrasings per facet. Show the facets to the user before spawning when the topic is broad.
4. Run `zotero_search` once per facet and note what is already in the library.

## Spawning

One child runs at a time and it cannot see this conversation, so each prompt must stand alone. Spawn one `subagent` per facet with `agent_type: research`, wait for its result, then spawn the next. Use this prompt, filled in:

```text
Research facet: <facet> (part of: <one-sentence problem>).
Queries to try: <q1> | <q2> | <q3>.
Use web_search source=openalex first (limit 10), then arxiv_search for work from the last 2 years.
For the 3 best venues you see, call web_search source=venues with the venue name.
For each strong paper, call web_search source=github with its title or method name.
Stop after 12 tool calls.
Return only a table, at most 8 rows, best first:
title | year | venue | cited_by | fwci | doi or arxiv id | oa link or "none" | repo url or "none" | one line: approach and how it was evaluated
Then one line "venues:" with name=h_index pairs, and one line "gaps:" naming what you could not find.
```

Already in the library, already covered by an earlier child: say so in the next child's prompt so it does not repeat them.

## Ranking

Merge the tables. Treat two rows as the same paper when the DOI, the arXiv id, or the normalized title matches. Score each paper and keep the parts visible:

| Part | Points | How |
| --- | --- | --- |
| Relevance | 0 to 3, counted three times | Does the abstract address the problem itself, not just share its words? |
| Impact | 0 to 3 | `fwci` 3.0 or more = 3, 1.5 = 2, 0.8 = 1. Without `fwci`: citations per year since publication, 30 = 3, 10 = 2, 3 = 1. |
| Recency | 0 to 2 | Last 2 years = 2, last 5 = 1. |
| Venue | 0 to 2 | `h_index` 150 or more = 2, 60 = 1. A preprint scores 0 here and is not penalized further. |
| Approach quality | 0 to 2 | Evaluated against baselines or real workloads, threat model or assumptions stated, results reproducible. |
| Engagement | 0 to 2 | Repository with 1000 stars = 2, 100 = 1, or a high `influential` count. |

Relevance outweighs impact on purpose: a famous paper that only mentions the topic must not lead the list. A paper with relevance below 2 is dropped whatever else it scores. Change the weights when the user says what matters to them, and say which weights were used.

Before finalizing, open the top 5 with `arxiv_get_paper` or `zotero_read` and confirm the one-line summary against the abstract. Drop a row whose claim you could not confirm.

## Code links

Take repository URLs from the abstract, the arXiv comment line, and the child's GitHub search. Full-text scanning for links works only for papers in Zotero (`zotero_read` with `include_pdf_text`). Check each kept repository with `github_repo`: it should name the paper or its method, and report stars, license and last push. A repository that merely shares a name with the method is not the paper's code.

## Output

1. Ranked table: rank, title, year, venue, `cited_by` / `fwci`, score parts, repository, access (`zotero`, `open`, or `needs access`).
2. Read first: three picks, one line each on why.
3. Needs institutional access: DOIs the user can open through their library and save with the Zotero connector.
4. Import list: DOIs and arXiv ids not yet in Zotero, one per line.
5. Gaps: facets with thin results, and sources that failed.

A worked example for "sandboxing approaches" is in `references/example-sandboxing.md`.
