# Example: "sandboxing approaches"

Problem, restated: which mechanisms confine untrusted code or an autonomous agent on a single machine, and how well do they hold?

## Facets and queries

| Facet | Queries |
| --- | --- |
| OS-level confinement | Linux sandboxing seccomp namespaces Landlock / process sandboxing mechanisms |
| Virtualization | microVM lightweight virtualization isolation Firecracker gVisor / sandboxed containers unikernels |
| Language and runtime | WebAssembly sandboxing software fault isolation / native code sandboxing runtimes |
| Agent sandboxing | sandboxing LLM agents code execution isolation / execution isolation LLM systems |
| Escapes and evaluation | container escape vulnerabilities empirical study / sandbox escape benchmark |

## Sample of what the children bring back

Pulled from `web_search source=openalex` on 2026-11-29, 8 hits per facet, 39 unique papers. This is raw material before ranking, not a reading list. Numbers change over time.

| Facet | Year | Venue | cited_by | fwci | Title |
| --- | --- | --- | --- | --- | --- |
| Agents | 2024 | ICLR | 3087 | 199.68 | AgentBench: Evaluating LLMs as Agents |
| Agents | 2025 | NDSS | 240 | 67.02 | IsolateGPT: An Execution Isolation Architecture for LLM-Based Systems |
| Agents | 2026 | ICML | 35 | 40.84 | Quantifying Frontier LLM Capabilities for Container Sandbox Escape |
| Escapes | 2025 | ACM Computing Surveys | 86 | 30.13 | A Container Security Survey: Exploits, Attacks, and Defenses |
| Runtime | 2025 | Computer Science Review | 27 | 9.60 | WebAssembly and security: A review |
| Virtualization | 2020 | ACM VEE | 71 | 4.66 | Blending containers and virtual machines: a study of firecracker and gVisor |
| OS-level | 2023 | RAID | 25 | 3.26 | NatiSand: Native Code Sandboxing for JavaScript Runtimes |
| Runtime | 2022 | PACMPL | 29 | 2.80 | Isolation without taxation: near-zero-cost transitions for WebAssembly and SFI |
| OS-level | 2023 | AsiaCCS | 21 | 2.74 | Cage4Deno: A Fine-Grained Sandbox for Deno Subprocesses |

## What the ranking step does with it

- AgentBench has by far the highest impact and is dropped: it evaluates agents and only uses a sandbox. Relevance is below 2.
- IsolateGPT and the sandbox-escape study move to the top: relevance 3, impact 3, recent, strong venues.
- The two surveys are kept as entry points, marked as surveys rather than approaches.
- The Firecracker and gVisor study keeps its place despite its age, because it is the comparison the virtualization facet needs.
- The OS-level facet came back thin: no paper on Landlock itself. That goes under gaps, with a note to retry with "unprivileged sandboxing Linux security module".
