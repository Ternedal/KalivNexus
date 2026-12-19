# Proposal: offering Nexus-approved capabilities to Kaliv without execution (X-A05)

Date: 2026-12-19. **Status: proposal, not decided.** Nothing in this file is
implemented. Tracking: ModelRig #2541 (slice X-A05, Experience track).

## The question

User journey X-A05: *"Capabilities that were reviewed and approved in Nexus can
be offered to Kaliv, without anything being executed."* Today there is no path at
all. Before anyone writes an export or an importer, the decision is **what
"offered" may mean**, because ModelRig's tool rules leave little room.

## Facts this rests on

Verified in the code and docs on `main` (KalivNexus `e2a77fa`, ModelRig `5cb6d4f`):

- ModelRig `worker/app/tools.py`, load-bearing rule 1: *"The REGISTRY IS CODE.
  Not a table, not config, not something the model can write to."* The same
  docstring requires an OS boundary *"before running a third-party MCP server"*.
- ModelRig `docs/KALIV_ECOSYSTEM.md`: *"No integration. KalivNexus does not call
  ModelRig, and ModelRig does not call KalivNexus."* This README says the same:
  no ModelRig client and no tool-schema export exist.
- Nexus ADR-001: ModelRig keeps user identity, policy, approval and durable-memory
  authority. Open decisions include the transport between ModelRig and Nexus.
- `scripts/persistent_registry.py` holds manifests (v0.1) with
  `manifest_sha256`, status `disabled` or `revoked`, append-only lifecycle events
  and human reviews (`approved`/`rejected`) bound to the manifest's SHA-256. A
  review is recorded *"without granting any runtime authority"*.
- Manifest v0.1 carries what ModelRig's tool classification needs (operation,
  network hosts, data classification, external transfer, limits). The runtime
  registry behind `/v1/tools` (OpenAPI operations, MCP tools) does not; its
  `approved` status is a manual registry state without that classification.

## Options

**A. A read-only, hash-bound snapshot that Kaliv can show, never call.**
Nexus exports the approved, non-revoked manifests as one deterministic JSON
snapshot. ModelRig verifies and shows it as a catalog ("approved in Nexus, not
active"). Nothing is registered as a tool; the model never sees it as callable.

**B. One reviewed code change per capability that should become a tool.**
To make one capability callable, someone writes a ModelRig PR that adds it to
the code registry, with ModelRig's own classification, confirmation rules and
tests, citing the snapshot entry (capability ID + manifest SHA-256) as its
origin. The registry stays code; Nexus only supplies the reviewed input.

**C. Dynamic registration at runtime.** ModelRig reads Nexus' approved list and
registers tools from it. This contradicts rule 1 ("registry is code") outright,
turns a review in another repository into runtime authority in ModelRig, and
would need the OS boundary the tools docstring demands first.

## Recommendation

**A now, B per capability later, C not without a new ModelRig ADR.**
A gives the user journey its first visible step at no new trust: a snapshot is
data, verified by hash, shown as data. B keeps every activation a human-reviewed
code change. C is rejected for the reasons above.

## Snapshot format (sketch for option A)

```json
{
  "format": "kaliv-nexus-capability-snapshot/v0",
  "generated_at": "2026-12-19T15:00:00Z",
  "execution": "none",
  "source": {"registry": "persistent_registry", "nexus_commit": "<sha>"},
  "capabilities": [
    {
      "capability_id": "weather.current.read",
      "manifest_sha256": "<64 hex>",
      "manifest": { "...": "the stored v0.1 manifest, unchanged" },
      "review": {"review_id": 3, "decision": "approved", "reviewer": "anders",
                  "manifest_sha256": "<64 hex>", "occurred_at": "..."}
    }
  ],
  "snapshot_sha256": "<SHA-256 of the canonical JSON without this field>"
}
```

Selection rule: status `disabled` (not `revoked`), and the **latest** review for
the capability's **current** `manifest_sha256` is `approved`. A rejected, older,
or other-manifest review excludes it. Canonical JSON: sorted keys, no
insignificant whitespace, UTF-8.

`execution: "none"` is a contract, not a hint: a consumer that finds any other
value refuses the snapshot.

## What ModelRig would do with it (option A, later slice)

- Import is a file the operator hands over. No network between ModelRig and
  Nexus in v0 (the transport stays an open decision).
- Verify format, `execution == "none"`, `snapshot_sha256`, each
  `manifest_sha256` against its manifest, and that every manifest validates
  against v0.1. Any failure refuses the whole snapshot.
- Show the entries in the Control Center as a catalog, with `generated_at` and
  its age. Never add them to `ToolGate`, never put them in a prompt as tools.
- Revocation: a new snapshot without the entry replaces the old one. There is no
  partial update.

## Slices

| Slice | Repository | Content | Needs |
|---|---|---|---|
| X-A05a | KalivNexus | `export_capability_snapshot.py` and `verify_capability_snapshot.py`, offline, with negative tests (revoked, rejected, review for another manifest, tampered snapshot, `execution` ≠ `none`) | decision on option A |
| X-A05b | ModelRig | read-only import and Control Center display; a test that nothing reaches `ToolGate` or a prompt | X-A05a, a free ModelRig slot, Anders' decision on where it is shown |
| X-A05c… | ModelRig | per capability: a normal tool PR under the existing tool rules | a concrete capability Anders wants, its own review |

## Decisions for Anders

1. **Direction:** A now, B per capability later, C rejected (or another choice).
2. **Transport for v0:** operator file import, no network between ModelRig and
   Nexus.
3. **Where the catalog is shown:** Control Center only, or also the apps.

## Non-goals

- No activation, no execution, no credential handling, no schema change.
- No change to the runtime registry behind `/v1/tools` or to MCP inspection.
- No claim that an `approved` review is a security certification.
