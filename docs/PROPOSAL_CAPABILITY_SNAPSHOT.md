# Proposal: offering Nexus-approved capabilities to Kaliv without execution (X-A05)

Date: 2026-12-19. **Status: decided: option A (Anders, 2026-12-19; ModelRig
#2541).** Transport in v0 is operator file import without signing, the catalog
is shown in the Control Center only, and reviewer identity is kept but shown
only there. X-A05a (Nexus export and verification) is implemented, see
[CAPABILITY_SNAPSHOT.md](CAPABILITY_SNAPSHOT.md). X-A05b (ModelRig import) and
everything else in this file is not. Tracking: ModelRig #2541 (slice X-A05,
Experience track).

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
- Nexus ADR-001 (itself **status: proposed**): ModelRig keeps user identity,
  policy, approval and durable-memory authority. The transport between ModelRig
  and Nexus is listed as an open decision.
- `scripts/persistent_registry.py` holds manifests (v0.1) with
  `manifest_sha256` (SHA-256 of `json.dumps(manifest, sort_keys=True,
  separators=(",", ":"), ensure_ascii=False)` in UTF-8), status `disabled` or
  `revoked`, append-only lifecycle events, and human reviews
  (`approved`/`rejected`) with an increasing `review_id`, each bound to the
  manifest's SHA-256. A review is recorded *"without granting any runtime
  authority"*, and `execute()` always raises `PermissionError`.
- Manifest v0.1 carries what ModelRig's tool classification needs (operation,
  network hosts, data classification, external transfer, limits). The runtime
  registry behind `/v1/tools` merges OpenAPI and MCP metadata with
  `executable: false`; its `approved` status is a manual registry state without
  the v0.1 classification. (Inferred from the README and `nexus/main.py`; every
  field of the two runtime registries has not been checked.)

## Options

**A. A read-only snapshot that Kaliv can show, never call.**
Nexus exports the approved, non-revoked manifests as one deterministic JSON
snapshot. ModelRig checks it and shows it as a catalog ("reported approved in
Nexus at export time, not active"). Nothing is registered as a tool, and the
catalog never reaches any model input.

**B. One reviewed code change per capability that should become a tool.**
To make one capability callable, someone writes a ModelRig PR that adds it to
the code registry, with ModelRig's own classification, confirmation rules and
tests, citing the snapshot entry (capability ID + manifest SHA-256) as its
origin. The registry stays code; Nexus only supplies the reviewed input. The
reviewer of that PR re-checks the manifest against Nexus itself, not only
against the snapshot.

**C. Dynamic registration at runtime.** ModelRig reads Nexus' approved list and
registers tools from it. This contradicts rule 1 ("registry is code") outright,
turns a review in another repository into runtime authority in ModelRig, and
would need the OS boundary the tools docstring demands first.

## Recommendation

**A now, B per capability later, C not without a new ModelRig ADR** (necessary,
not sufficient). A gives the user journey its first visible step without new
**execution** authority: a snapshot is data and is shown as data. It does add a
new **input** to ModelRig, so the trust model below says what that input can and
cannot prove. B keeps every activation a human-reviewed code change.

## Trust model (option A, v0)

Three properties, kept apart:

| Property | Question | What v0 gives |
|---|---|---|
| Integrity | Is the file internally consistent and undamaged? | Yes: the hashes and invariants below. Detects corruption and inconsistent edits. |
| Authenticity | Did Nexus produce it? | **No cryptographic proof.** A SHA-256 inside the same file proves nothing about its author: anyone who can edit the file can recompute every hash, including a fabricated review. |
| Authorization | Does it grant anything? | Nothing. A Nexus review is not ModelRig authority (ADR-001), and an `approved` review is not a security certification. |

**The trust boundary in v0 is the operator import.** ModelRig believes a snapshot
came from Nexus only because the operator (Anders) handed it over on the rig. The
catalog says so in plain words ("imported by the operator; not signed"). A
forged snapshot can at most show a wrong catalog entry; it cannot make anything
callable, because no path leads from the catalog to `ToolGate` or a prompt. The
residual risk is that a wrong entry influences a later option B decision, which
is why B re-checks against Nexus.

Signing (for example an Ed25519 key held by the Nexus operator, with the public
key pinned in ModelRig code) would add authenticity. It is listed as an open
decision, not part of v0.

## Snapshot format (sketch for option A)

```json
{
  "format": "kaliv-nexus-capability-snapshot/v0",
  "source_id": "<UUID created once per Nexus registry database>",
  "generation": 7,
  "generated_at": "2026-12-19T15:00:00Z",
  "execution": "none",
  "source": {"registry": "persistent_registry", "nexus_commit": "<sha>"},
  "capabilities": [
    {
      "capability_id": "weather.current.read",
      "lifecycle_status": "disabled",
      "manifest_sha256": "<64 hex>",
      "manifest": { "...": "the stored v0.1 manifest, unchanged" },
      "review": {"review_id": 3, "decision": "approved", "reviewer": "anders",
                  "manifest_sha256": "<64 hex>", "occurred_at": "..."}
    }
  ],
  "snapshot_sha256": "<SHA-256 of the canonical JSON without this field>"
}
```

**Canonical JSON** is the same serializer the registry already uses for
`manifest_sha256`: `json.dumps(obj, sort_keys=True, separators=(",", ":"),
ensure_ascii=False)`, encoded as UTF-8. Further rules:

- `capabilities` is sorted by `capability_id`.
- A parser that meets a duplicate key refuses the file (no last-key-wins).
- **Only finite numbers.** Python's default `allow_nan=True` would emit `NaN`,
  `Infinity` and `-Infinity`, which are not JSON. The exporter serializes with
  `allow_nan=False` and fails the whole export (naming the capability) if any
  value is non-finite; the importer parses with a `parse_constant` that refuses
  those tokens anywhere in the file. For finite values `allow_nan` changes no
  output, so existing `manifest_sha256` values stay valid.
- Non-integer numbers can occur in `limits.max_cost_per_call_usd` and anywhere
  inside `input_schema` and `output_schema`. They keep Python's `json`
  representation; the importer re-serializes with the same serializer
  (ModelRig's worker is Python) rather than trusting the stored text.
- **Determinism means serialization, not repeated export.** The same snapshot
  object, including `source_id`, `generation` and `generated_at`, always gives
  identical bytes and the same `snapshot_sha256`. Two exports are two snapshots:
  each gets a new generation, and so a different `snapshot_sha256`, even when
  the capability content is unchanged.

**Selection rule (export):** a capability is included only if

1. its lifecycle status is `disabled` (never `revoked`), and
2. among its reviews whose `manifest_sha256` equals the capability's **current**
   `manifest_sha256`, the one with the **highest `review_id`** has decision
   `approved`.

So a capability with no review, or only reviews of another manifest, is left
out; a newer `rejected` excludes it; an older `rejected` followed by a newer
`approved` for the same manifest does not.

**Generation and consistent export.** Nexus stores `source_id` and the last
issued `generation` in its registry database. One export is **one SQLite write
transaction** (`BEGIN IMMEDIATE`) that increments the generation, reads
`generated_at` once, and reads capabilities and reviews. Consequences:

- Two concurrent exports cannot reserve the same generation: the second waits
  for the first to commit and gets the next number.
- A concurrent revoke or review lands wholly before or wholly after the snapshot.
- If writing the file fails after the commit, that generation is simply unused.
  Gaps are allowed: the importer requires a higher generation, not exactly +1.

## Import invariants (option A, ModelRig, later slice)

Any failure refuses the **whole** snapshot; the previous catalog stays as it was.

1. `format` is exactly `kaliv-nexus-capability-snapshot/v0`, and the rollback
   fields are present and valid:
   - `source_id` is a string in canonical UUID form, lowercase, 8-4-4-4-12 hex
     (`str(uuid.UUID(v)) == v`). `null`, an empty string, uppercase or braces are
     refused.
   - `generation` is a JSON integer ≥ 1. Booleans are refused explicitly (in
     Python `True` is an `int`, so the check is `type(v) is int`), as are `0`,
     negative numbers, `7.5`, `7.0` and the string `"7"`.
   - `generated_at` is a UTC timestamp in exactly the form
     `YYYY-MM-DDTHH:MM:SSZ` and a valid date and time.
2. `execution` is present and is the string `"none"` exactly. `"NONE"`,
   `"execute"`, `null`, `false` and a missing field are refused.
3. `snapshot_sha256` matches the canonical JSON without that field.
4. `capability_id` values are unique and sorted.
5. For every entry:
   - `manifest` validates against manifest v0.1;
   - `manifest_sha256` equals the SHA-256 of the canonical `manifest`;
   - `capability_id` equals `manifest.capability_id`;
   - `lifecycle_status` is exactly `disabled`;
   - `review.decision` is exactly `approved`;
   - `review.manifest_sha256` equals the entry's `manifest_sha256`.
6. **Rollback:** ModelRig persists the highest accepted `generation` per
   `source_id`. A lower generation is refused. The same generation is accepted
   only with the same `snapshot_sha256` (an idempotent re-import); otherwise it
   is refused. A new `source_id` is refused unless the operator first runs an
   explicit, logged reset. The reset clears the catalog and the active source but
   **keeps the high-water marks of every former source**, so returning later to a
   former source still requires a generation above its stored mark.
7. **Atomic commit:** the catalog, the active `source_id`, its `generation` and
   `snapshot_sha256`, and the per-source high-water marks are stored as **one
   durable state** that changes in one step (one SQLite transaction, or one file
   written to a temporary name, fsynced, then renamed over the old one). A crash
   or failure at any point leaves either the complete old state or the complete
   new state, never a new catalog with an old counter or the reverse.

**What the importer can check, and what it must take on trust from the exporter:**

| Checked by the importer | Taken on trust (without signing) |
|---|---|
| Internal consistency (5), hashes (3, 5), schema | That `lifecycle_status` was the live status at export |
| That an entry claims an `approved` review of exactly this manifest | That the review is the latest one, and that it happened at all |
| No re-import of an older generation from the same source (6) | That the file came from Nexus (see the trust model) |
| | That nothing was left out (omission only removes catalog entries, the fail-safe direction) |

Rule 6 stops an **accidental** re-import of an old snapshot after a revocation.
Without signing it does not stop a **deliberate** forgery, which can simply
claim a higher generation. Offline revocation in v0 therefore means: Nexus
revokes, the operator exports and imports the next generation, and the catalog
always states that it reflects approval status **at `generated_at`**, with its
age. No live check against Nexus in v0.

## Isolation invariant (option A)

The catalog is display data for the operator. It is never:

- registered in `ToolGate` or the code registry;
- placed in a prompt, a system prompt, RAG, memory, or any automatic context
  enrichment;
- sent to a model in any other form.

Manifest text (`display_name`, `description` and others) is untrusted. It is
rendered as plain text: no HTML or Markdown interpretation, no active links, no
automatic fetching of external resources (icons, URLs, hosts).

## Slices

| Slice | Repository | Content | Needs |
|---|---|---|---|
| X-A05a | KalivNexus | `export_capability_snapshot.py` and `verify_capability_snapshot.py`, offline; source ID and generation counter in the registry database, reserved atomically per export | decision on option A |
| X-A05b | ModelRig | read-only import and Control Center display, invariants 1–7, isolation invariant | X-A05a, a free ModelRig slot, Anders' decision on where it is shown |
| X-A05c… | ModelRig | per capability: a normal tool PR under the existing tool rules | a concrete capability Anders wants, its own review |

**Required negative tests.**
X-A05a (export): revoked capability; no review; only a review of another
manifest; newest review `rejected`; older `rejected` then newer `approved`
(included); revoke during export (consistent result); two concurrent exports get
two different generations; two sequential exports of unchanged content get
different generations and different `snapshot_sha256`; serializing the same
snapshot object twice gives identical bytes; a manifest with a non-finite number
fails the export; existing `manifest_sha256` values are unchanged by
`allow_nan=False`.
X-A05b (import), one test per invariant: wrong `format`; each invalid
`source_id` (missing, `null`, empty, non-UUID, uppercase), `generation` (missing,
`true`, `0`, `-1`, `7.5`, `7.0`, `"7"`) and `generated_at` (missing, no `Z`,
offset form, invalid date); each refused `execution` value; tampered
`snapshot_sha256`; tampered manifest with a stale and with a recomputed
`manifest_sha256`; `capability_id` ≠ `manifest.capability_id`; duplicate and
unsorted IDs; duplicate JSON key; `NaN` and `Infinity` tokens; `lifecycle_status`
≠ `disabled`; `decision` ≠ `approved`; review bound to another manifest;
manifest failing v0.1; lower generation; same generation with another hash; new
`source_id` without a reset; a former source returning at or below its kept
high-water mark. Atomicity: a failure injected between each write step of an
import leaves the complete old state; the high-water mark survives a restart.
Plus: a failed import leaves the previous catalog unchanged, nothing from the
catalog reaches `ToolGate` or any model input, and manifest text containing
HTML, Markdown links or URLs is rendered inert.
X-A05b positive tests: first import; idempotent re-import of the same snapshot
(no change, no error); import of a higher generation; a gap in generations;
switching source after an explicit reset.

## Decisions for Anders

1. **Direction:** A now, B per capability later, C rejected (or another choice).
2. **Transport and trust in v0:** operator file import as the trust boundary,
   no network between ModelRig and Nexus, no signing yet (signing as a later
   option).
3. **Where the catalog is shown:** Control Center only, or also the apps.
4. **Reviewer identity:** keep `reviewer` in the snapshot for the Control Center
   only, and never send it to client apps (proposed), or leave it out.

## Non-goals

- No activation, no execution, no credential handling, no schema change.
- No change to the runtime registry behind `/v1/tools` or to MCP inspection.
- No claim that an `approved` review is a security certification, and no claim
  that a hash proves who made the snapshot.
