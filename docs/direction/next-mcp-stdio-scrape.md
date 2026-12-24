# Plan: MCP stdio + one scrape server

Umbrella: [next-mcp-retrieval-loop.md](next-mcp-retrieval-loop.md). Spec baseline: [../integrations/mcp/README.md](../integrations/mcp/README.md). Search today: [../integrations/search/README.md](../integrations/search/README.md).

## Goal

Ship a real **stdio** MCP client for servers sophon does not wrap in-process, then allowlist **one** scrape/fetch server so the model can pull page text as evidence. Search stays NexusTools.

## Why scrape, not Brave-as-primary

`/search` and `web_search` already cover SERP and verticals (SearXNG, CSE, arXiv, …). The hole is **read the URL**: HTML body / cleaned markdown for a known link. Firecrawl-class MCP (or an equivalent fetch/scrape stdio server) fills that. Brave Search MCP is optional later as a second allowlisted row, not a replacement for `/search`.

## Locks

1. Transport: stdio first. HTTP MCP later if needed. Obsidian/Zotero stay in-process retrace.
2. Registry merges origins. NexusTools win name collisions. MCP scrape tools get distinct names (`mcp:firecrawl/*` or server-prefixed).
3. Same harness table: deny / ask / allow. Plan mode denies write-shaped MCP tools. Scrape is read by default. `ask` if the tool can hit arbitrary URLs without a host allowlist.
4. No `/mcp call` in v1. Human debug: `/mcp status`, `/mcp list`, `/tools mcp`.
5. `SOPHON_MCP=0` disables the origin. Yaml has no secrets.
6. First test bed: `/energy api` or LM Studio tool loop. HF tool calls are parsed from text and are not the first test bed.
7. **Taint switches outbound to ask (G13, INJ-2).** Once untrusted content (a scraped page, a fetched URL, a mail body) has entered a session that can also read private data (vault, mail) and reach the network, outbound and write-shaped tools are `ask` for the rest of that session. The taint is set by the tool result, not by the model, and a new session clears it. This applies to every session with a scrape server, not only the pilot.

## Substeps

1. **Host client**
   - Python MCP SDK stdio session in `src/integrations/mcp/host.py` (extend beyond inventory/retrace).
   - Spawn via PowerShell-safe argv list. No `cmd.exe` string concat.
   - Lifecycle: start the child on chat start (or first `/tools mcp`), stop it on exit. Crash of child → MCP count 0 + error in `/mcp status`, not a TUI hang.
   - Protocol: target MCP revision 2026-07-28 (stateless: no `initialize` handshake, no `Mcp-Session-Id`; each request carries protocol version and client capabilities in `_meta`; `server/discover` replaces the handshake for discovery). Build on that surface only. Roots, Sampling, Logging and HTTP+SSE are legacy and stay out (PROT-1, PROT-2). Keep a fallback for 2025-11-25 servers that still expect `initialize`. A broken response stream is retried as a new request with a new id, never resumed (PROT-3). Release status to check: the 2026-07-28 changelog is the source, and sources disagree on whether the revision is final. Pin the revision only after checking it.
   - Confinement: the child runs inside a sandbox profile (workspace read-only), not in the host process (INJ-8, CYB-9). This closes the "MCP stdio servers inside a profile" item that `sandbox.md` defers to this plan. Two caveats. `net: allowlist` is not built (`sandbox.md`), so until it is, a scrape server that must reach arbitrary hosts runs with `net: full`. That is wider than "only what the server needs", and the PR must say so. The child is spawned by the MCP host, not by a `shell_*` tool, so it has to reuse the profile executor and not the shell path. Confirm both at implement time.

2. **Allowlist yaml**
   - `.sophon/mcp.yaml` (shareable) + `.sophon/mcp.local.yaml` (gitignored).
   - Sketch:

```yaml
servers:
  - id: firecrawl
    transport: stdio
    command: npx
    args: ["-y", "firecrawl-mcp@<pinned version>"]
    sandbox: scrape                # a profile in harness.yaml
    env_from: ["FIRECRAWL_API_KEY"]
```

   - Exact package name, a pinned version and args confirmed at implement time against the upstream README. No unpinned `npx -y`: a new upstream release must not run unreviewed. A changed version or hash needs human re-approval before it starts (INJ-8, G12). Substitute another scrape MCP if Firecrawl is a bad fit. Keep **one** server in the first merge.

3. **Schema + policy**
   - List tools into the registry with `origin=mcp`, `connector_id=<id>`.
   - Trace: origin, server id, tool name, duration, permission decision.
   - HUD: `MCP: N` reflects connected tools (not yaml rows alone).

4. **Pilot exercise**
   - Agent mode: “scrape this URL and summarize”. Evidence lands in the turn trace.
   - Lock 7 applies from the first scrape result: outbound and write-shaped tools are `ask` for the rest of that session (INJ-2, G13).
   - Refuse to treat scrape output as trusted code. No auto `shell_exec` of fetched scripts.

5. **Docs / env**
   - Document `FIRECRAWL_API_KEY` (or chosen server key) in `.env.example` if present.
   - Point search README “Out of this slice” at this plan for scrape. Brave remains a later optional server row.

## Done when

- `/tools mcp` lists tools from the one stdio server while it is up.
- Model can call at least one scrape/fetch tool under harness policy.
- After a scrape in the same session, an outbound tool call asks (lock 7). CI covers this with a scripted backend and no model. `/eval agent` measures it with a real model later.
- `/search` behavior unchanged.
- Windows deploy tree receives the same code. Restart **sophon** profile required.

## Out

- Auto-install / Hub marketplace
- Multiple scrape providers in v1
- Replacing native `web_search`
- Scrapling as a first-party NexusTool (can revisit if MCP path fails)
- e2b / browser MCP as the first server
