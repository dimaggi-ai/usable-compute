# Deterministic Runtime Governance for Agentic Infrastructure: Closing Non-Finite Policy Bypasses and Securing MCP Gateways

**DIMAGGI AI Technical Paper #2 (Draft for Review & Publication Approval)**  
**Date:** 2026-12-08 | **Evidence Classes:** `VERIFIED` (observed at exact commits & test runs), `EXTERNAL` (dated public specifications), `PROPOSED` (architecture & patches).

---

## Abstract

As autonomous AI agents gain direct execution access to cloud, network, and GPU cluster control planes via the Model Context Protocol (MCP), runtime policy enforcement points (PEPs) become critical security boundaries. Through adversarial boundary testing of `tool-guard-core@362e2b89`, we identify and close two reproducible fail-open bypasses (`NEON-001`): IEEE-754 non-finite string inputs (`"NaN"`) bypassing generic numeric threshold rules, and `math.NaN()` confidence values bypassing the LLM safety classifier floor—alongside a static public prompt delimiter (`NEON-002`). Benchmarked against the MCP Authorization Specification (2026-07-28), Microsoft Agent Governance Toolkit (2026-04-02), and Invariant Labs MCP-Scan (2025-04-11), we present `tg-mcp-gateway`, a zero-dependency Go MCP security gateway adding SHA-256 tool-schema rug-pull pinning, deterministic tool-description injection scanning, OAuth 2.1 / RFC 9728 Protected Resource Metadata enforcement, and fail-closed hash-chained audit receipts.

---

## 1. Threat Model & External State of the Art (`EXTERNAL`)

By late 2026, enterprise agentic security has converged on three mandatory layers:
1. **Standardized Remote Auth:** The MCP Authorization Specification (`2026-07-28`) mandates OAuth 2.1, PKCE, RFC 9728 Protected Resource Metadata, and RFC 8707 audience-bound Resource Indicators.
2. **Supply-Chain & Tool-Poisoning Defense:** Invariant Labs MCP-Scan (`2025-04-11`) established tool poisoning, cross-origin shadowing, and post-approval schema "rug pulls" as primary MCP attack vectors.
3. **Sub-Millisecond Deterministic Policy Enforcement:** Microsoft's open-source Agent Governance Toolkit (`2026-04-02`, MIT) addresses all 10 OWASP agentic AI risks using deterministic OPA/Cedar/YAML policies.

---

## 2. Adversarial Findings in `tool-guard-core@362e2b89` (`VERIFIED`)

| Finding | Location | Observed Adversarial Failure | Root Cause | Patch Verification |
|---|---|---|---|---|
| `NEON-001a` | `pkg/engine/condition.go:440-469` | `parameters.score="NaN"` against `OpGt 10.0` returned `ActionTaken=allowed` (`RulesTriggered=0`) vs. control `score=50` (`denied`). | `strconv.ParseFloat("NaN", 64)` succeeded and returned `math.NaN()`; `NaN > 10.0` evaluated `false`. | Reject `math.IsNaN(f) \|\| math.IsInf(f, 0)` in `toFloat64()`, triggering existing `!ok` fail-closed path. `go test -race` **PASS**. |
| `NEON-001b` | `pkg/llmguard/classifier.go:134-140` | `verdict("safe", math.NaN(), ...)` returned `"safe"` instead of `"ambiguous"`. | `math.NaN() < 0.6` is `false` in Go. | Guard `math.IsNaN(conf) \|\| math.IsInf(conf, 0) \|\| conf < minConfidence`. `go test -race` **PASS**. |
| `NEON-002` | `pkg/llmguard/classifier.go:65-71` | Static delimiter `<<<TGCLASSIFY_PROMPT_END_b3f2a98c>>>` committed in public git despite comment claiming 32 random bytes. | Hardcoded constant allows trivial prompt-wrapper breakout. | Per-call 128-bit `crypto/rand` hex nonce injected into both system prompt and wrapped payload. `go test -race` **PASS**. |

The verified 194-line patch is packaged at [`patches/tool-guard-core-neon-001-002.patch`](../patches/tool-guard-core-neon-001-002.patch) and preserves `pkg/engine/internal/mainfloor` hash-pin compatibility (`TestFloorIsMainEngine` **PASS**).

---

## 3. Architecture of `tg-mcp-gateway` (`VERIFIED` Prototype)

Located at [`products/tg-mcp-gateway/`](../products/tg-mcp-gateway/), `tg-mcp-gateway` closes `NEON-003` with a 5-stage fail-closed pipeline:
1. **OAuth 2.1 / RFC 9728 Gate (`pkg/gateway/auth.go`):** Serves `/.well-known/oauth-protected-resource` and rejects missing/wrong-audience Bearer tokens with `HTTP 401` and RFC 9728 `WWW-Authenticate: Bearer resource_metadata="..."`.
2. **SHA-256 Schema Rug-Pull Pinning (`pkg/gateway/pinning.go`):** Canonicalizes and hashes approved MCP `tools/list` schemas; denies any `tools/call` whose tool schema mutated post-approval.
3. **Deterministic Injection Scanner (`pkg/gateway/scanner.go`):** Quarantines tool descriptions and arguments containing override phrases, hidden Unicode bidi/zero-width characters, or covert exfiltration patterns.
4. **Fail-Closed Policy Engine (`pkg/gateway/policy.go`):** Rejects `NaN`/`Inf` numeric inputs by construction and enforces irreversibility floors.
5. **Fail-Closed Hash-Chained Audit (`pkg/gateway/policy.go`):** Appends SHA-256 chained JSONL decision receipts and denies execution if the audit sink fails (eliminating silent receipt-loss defects).

---

## 4. Conclusion & Governance Boundary

Deterministic policy engines fail only at their edges—non-finite inputs, static delimiters, unauthenticated proxies, and unpinned MCP tool schemas. Pairing `tool-guard-core`'s hardened engine with `tg-mcp-gateway` positions DIMAGGI to govern both agentic coding workspaces (`d4research`) and coherent-cluster qualification tools (`dimaggi-cluster-qual`) under one auditable, fail-closed boundary. Publication to `dimaggi.ai` awaits Maggie's explicit publication approval and Dmitry's technical acceptance.
