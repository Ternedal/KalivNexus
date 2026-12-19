# Capability snapshot (X-A05a)

Status: **implemented in KalivNexus, offline only.** Nothing in ModelRig reads
a snapshot yet (that is slice X-A05b). Design and decisions:
[PROPOSAL_CAPABILITY_SNAPSHOT.md](PROPOSAL_CAPABILITY_SNAPSHOT.md) (KalivNexus
#56; Anders chose option A on 2026-12-19, see ModelRig #2541).

A snapshot is a JSON file listing the capabilities in the persistent registry
that are **not revoked** and whose **latest review of their current manifest**
is `approved`. It is data, never a tool list: `execution` is always `"none"`.
The code calls no provider, reads no credentials and uses no network.

## Use

```bash
python -m scripts.export_capability_snapshot \
  --database registry.sqlite3 \
  --nexus-commit "$(git rev-parse HEAD)" \
  --output snapshot.json

python -m scripts.verify_capability_snapshot snapshot.json
```

- The export writes a new file only (never overwrites), with mode `0600`.
- Every successful export uses the next `generation`. If the file cannot be
  written, that generation stays unused (gaps are allowed).
- A locked database is waited for up to `--busy-timeout` seconds (0–60,
  default 5; other values are refused);
  then the export is refused with exit code 2 and uses no generation.

## What is guaranteed

| Property | How |
|---|---|
| One consistent view | One `BEGIN IMMEDIATE` transaction reserves the generation and reads capabilities and reviews; concurrent exports take turns, and a concurrent revoke lands wholly before or after. Any error rolls back. |
| Selection | `status='disabled'`, and the review with the highest `review_id` among reviews of the current `manifest_sha256` is `approved`. |
| Fail closed on registry state | A stored manifest is parsed with the same strict parser as verification (duplicate keys and non-finite numbers refused); one whose hash, ID or v0.1 validity does not match is refused, not exported. |
| Canonical JSON | The registry's serializer with `allow_nan=False`. Non-finite numbers are refused, including overflow such as `1e400`. |
| Verification | `verify_snapshot` checks invariants 1–5 of the proposal: exact field sets, format, `source_id` (canonical lowercase UUID), `generation` (integer ≥ 1, booleans refused), `generated_at` (`YYYY-MM-DDTHH:MM:SSZ`), `execution == "none"`, `snapshot_sha256`, unique sorted IDs, and per entry v0.1 validity, manifest hash, ID binding, `lifecycle_status == "disabled"`, `decision == "approved"` and the review's binding to the entry's manifest. Duplicate JSON keys are refused. |

## What is not guaranteed

- **Origin.** A passing snapshot is internally consistent; it does not prove
  that Nexus made it. In v0 the operator's import is the trust boundary, and
  there is no signing.
- **Rollback and atomic state** (invariants 6–7) need the importer's own
  persisted state. They belong to ModelRig (X-A05b), not to this verifier,
  and so does durable import persistence (review note N11 on #56).
- **Currency.** A snapshot shows approval status at `generated_at`.

The source ID and generation counter live in a `snapshot_source` table in the
registry database, created by the first export.
