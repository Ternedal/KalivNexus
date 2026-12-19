"""X-A05a: read-only capability snapshot export and verification."""
import ast
import copy
import io
import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing, redirect_stdout, redirect_stderr
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from scripts import capability_snapshot as cs
from scripts.capability_snapshot import SnapshotBusyError, SnapshotError, export_snapshot, serialize, verify_snapshot
from scripts.export_capability_snapshot import main as export_main
from scripts.persistent_registry import PersistentManifestRegistry
from scripts.verify_capability_snapshot import main as verify_main

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = json.loads((ROOT / "examples/weather-readonly.manifest.json").read_text(encoding="utf-8"))
COMMIT = "a" * 40
FIXED = lambda: datetime(2026, 12, 19, 15, 0, 0, tzinfo=timezone.utc)  # noqa: E731


def manifest(capability_id="weather.current.read", **overrides):
    m = copy.deepcopy(EXAMPLE)
    m["capability_id"] = capability_id
    m.update(overrides)
    return m


def rehash(snapshot):
    """Recompute snapshot_sha256 so that only the mutated rule can fail."""
    body = {k: v for k, v in snapshot.items() if k != "snapshot_sha256"}
    snapshot["snapshot_sha256"] = cs._sha256(body)
    return snapshot


def as_bytes(snapshot):
    return json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = str(Path(self.tmp.name) / "registry.sqlite3")
        self.registry = PersistentManifestRegistry(self.db)

    def approve(self, capability_id="weather.current.read", **overrides):
        self.registry.register(manifest(capability_id, **overrides))
        self.registry.record_review(capability_id, "anders", "approved", "reviewed")
        return capability_id

    def export(self, **kwargs):
        kwargs.setdefault("nexus_commit", COMMIT)
        kwargs.setdefault("clock", FIXED)
        return export_snapshot(self.db, **kwargs)

    def ids(self, snapshot):
        return [entry["capability_id"] for entry in snapshot["capabilities"]]

    def generation_in_db(self):
        with closing(sqlite3.connect(self.db)) as db:
            try:
                row = db.execute("SELECT generation FROM snapshot_source").fetchone()
            except sqlite3.OperationalError:
                return None
        return row[0] if row else None


class ExportSelectionTests(Base):
    def test_empty_registry_exports_an_empty_valid_snapshot(self):
        snapshot = self.export()
        self.assertEqual(snapshot["capabilities"], [])
        self.assertEqual(snapshot["generation"], 1)
        self.assertEqual(snapshot["execution"], "none")
        verify_snapshot(serialize(snapshot))

    def test_approved_capability_is_included_with_its_review(self):
        self.approve()
        snapshot = self.export()
        (entry,) = snapshot["capabilities"]
        stored = self.registry.get("weather.current.read")
        self.assertEqual(entry["manifest"], stored["manifest"])
        self.assertEqual(entry["manifest_sha256"], stored["manifest_sha256"])
        self.assertEqual(entry["lifecycle_status"], "disabled")
        self.assertEqual(entry["review"]["decision"], "approved")
        self.assertEqual(entry["review"]["reviewer"], "anders")
        self.assertEqual(entry["review"]["manifest_sha256"], stored["manifest_sha256"])
        self.assertEqual(snapshot["generated_at"], "2026-12-19T15:00:00Z")
        verify_snapshot(serialize(snapshot))

    def test_unreviewed_capability_is_left_out(self):
        self.registry.register(manifest())
        self.assertEqual(self.ids(self.export()), [])

    def test_newest_rejected_review_excludes(self):
        self.approve()
        self.registry.record_review("weather.current.read", "anders", "rejected", "changed my mind")
        self.assertEqual(self.ids(self.export()), [])

    def test_older_rejected_then_newer_approved_is_included(self):
        self.registry.register(manifest())
        self.registry.record_review("weather.current.read", "anders", "rejected", "first look")
        self.registry.record_review("weather.current.read", "anders", "approved", "second look")
        (entry,) = self.export()["capabilities"]
        self.assertEqual(entry["review"]["review_id"], 2)

    def test_approval_of_another_manifest_does_not_count(self):
        self.registry.register(manifest())
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute(
                "INSERT INTO review_events (capability_id, reviewer, decision, reason, manifest_sha256) "
                "VALUES ('weather.current.read', 'anders', 'approved', 'old manifest', ?)",
                ("0" * 64,),
            )
        self.assertEqual(self.ids(self.export()), [])

    def test_newer_approval_of_another_manifest_does_not_mask_a_rejection(self):
        self.registry.register(manifest())
        self.registry.record_review("weather.current.read", "anders", "rejected", "no")
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute(
                "INSERT INTO review_events (capability_id, reviewer, decision, reason, manifest_sha256) "
                "VALUES ('weather.current.read', 'anders', 'approved', 'other manifest', ?)",
                ("0" * 64,),
            )
        self.assertEqual(self.ids(self.export()), [])

    def test_revoked_capability_is_left_out(self):
        self.approve()
        self.registry.revoke("weather.current.read", "provider terms changed")
        self.assertEqual(self.ids(self.export()), [])

    def test_capabilities_are_sorted(self):
        self.approve("weather.zz.read")
        self.approve("weather.aa.read")
        self.assertEqual(self.ids(self.export()), ["weather.aa.read", "weather.zz.read"])

    def test_invalid_nexus_commit_is_refused_without_using_a_generation(self):
        for bad in ("abc", "A" * 40, "g" * 40, None, "a" * 41):
            with self.subTest(bad=bad), self.assertRaises(SnapshotError):
                self.export(nexus_commit=bad)
        self.assertIsNone(self.generation_in_db())


class GenerationAndDeterminismTests(Base):
    def test_each_export_is_a_new_generation_with_a_new_hash(self):
        self.approve()
        first, second = self.export(), self.export()
        self.assertEqual((first["generation"], second["generation"]), (1, 2))
        self.assertEqual(first["source_id"], second["source_id"])
        self.assertEqual(first["capabilities"], second["capabilities"])
        self.assertNotEqual(first["snapshot_sha256"], second["snapshot_sha256"])

    def test_source_id_survives_a_restart(self):
        first = self.export()
        PersistentManifestRegistry(self.db)
        self.assertEqual(self.export()["source_id"], first["source_id"])

    def test_same_snapshot_object_serializes_to_identical_bytes(self):
        self.approve()
        snapshot = self.export()
        data = serialize(snapshot)
        self.assertEqual(data, serialize(copy.deepcopy(snapshot)))
        self.assertEqual(data, serialize(json.loads(data)))

    def test_concurrent_exports_get_different_generations(self):
        self.approve()
        results, errors = [], []
        barrier = threading.Barrier(4)

        def run():
            barrier.wait()
            try:
                results.append(self.export(busy_timeout=10)["generation"])
            except Exception as exc:  # pragma: no cover - reported below
                errors.append(exc)

        threads = [threading.Thread(target=run) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(sorted(results), [1, 2, 3, 4])

    def test_busy_database_refuses_safely_and_uses_no_generation(self):
        self.export()
        with closing(sqlite3.connect(self.db, isolation_level=None)) as holder:
            holder.execute("BEGIN IMMEDIATE")
            with self.assertRaises(SnapshotBusyError):
                self.export(busy_timeout=0.05)
            holder.execute("ROLLBACK")
        self.assertEqual(self.export()["generation"], 2)

    def test_revoke_cannot_interleave_with_an_export(self):
        self.approve()
        self.approve("weather.zz.read")
        attempts = []
        original = cs._latest_review

        def latest_review_then_try_to_revoke(db, capability_id, manifest_sha256):
            if not attempts:
                def writer():
                    try:
                        with closing(sqlite3.connect(self.db, timeout=0.05)) as other, other:
                            other.execute("UPDATE capabilities SET status='revoked' WHERE capability_id='weather.zz.read'")
                        attempts.append("written")
                    except sqlite3.OperationalError as exc:
                        attempts.append("blocked" if "locked" in str(exc) else f"other: {exc}")
                t = threading.Thread(target=writer)
                t.start()
                t.join()
            return original(db, capability_id, manifest_sha256)

        with mock.patch.object(cs, "_latest_review", latest_review_then_try_to_revoke):
            snapshot = self.export()
        self.assertEqual(attempts, ["blocked"])
        self.assertEqual(self.ids(snapshot), ["weather.current.read", "weather.zz.read"])
        self.registry.revoke("weather.zz.read", "now it lands, after the snapshot")
        self.assertEqual(self.ids(self.export()), ["weather.current.read"])

    def test_the_write_lock_is_taken_before_any_write(self):
        # Proves BEGIN IMMEDIATE itself, not the later generation UPDATE: the
        # probe runs right after BEGIN, before the export writes anything.
        self.export()  # the snapshot_source table exists from now on
        attempts = []
        original = cs._ensure_source_table

        def probe_then_ensure(db):
            def writer():
                try:
                    with closing(sqlite3.connect(self.db, timeout=0.05)) as other, other:
                        other.execute("UPDATE snapshot_source SET generation=generation+100")
                    attempts.append("written")
                except sqlite3.OperationalError as exc:
                    attempts.append("blocked" if "locked" in str(exc) else f"other: {exc}")
            t = threading.Thread(target=writer)
            t.start()
            t.join()
            return original(db)

        with mock.patch.object(cs, "_ensure_source_table", probe_then_ensure):
            self.assertEqual(self.export()["generation"], 2)
        self.assertEqual(attempts, ["blocked"])

    def test_invalid_busy_timeout_is_refused_without_using_a_generation(self):
        for bad in (-1, float("nan"), float("inf"), 61, "5", None, True):
            with self.subTest(bad=bad), self.assertRaisesRegex(SnapshotError, "busy_timeout"):
                self.export(busy_timeout=bad)
        self.assertIsNone(self.generation_in_db())
        self.assertEqual(self.export(busy_timeout=0)["generation"], 1)

    def test_failed_export_rolls_back_its_generation(self):
        self.approve()
        self.export()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE capabilities SET manifest_json=replace(manifest_json, 'Current weather', 'Tampered')")
        with self.assertRaisesRegex(SnapshotError, "hash mismatch"):
            self.export()
        self.assertEqual(self.generation_in_db(), 1)


class FiniteNumberTests(Base):
    def test_stored_manifest_with_a_duplicate_key_fails_the_export(self):
        # The stored hash matches the last-key-wins reading, so only strict
        # parsing can catch it (review P2.1).
        self.approve()
        self.export()
        with closing(sqlite3.connect(self.db)) as db, db:
            stored = db.execute("SELECT manifest_json, manifest_sha256 FROM capabilities").fetchone()
            ambiguous = '{"display_name":"Hidden first value",' + stored[0][1:]
            self.assertEqual(cs._sha256(json.loads(ambiguous)), stored[1])
            db.execute("UPDATE capabilities SET manifest_json=?", (ambiguous,))
        with self.assertRaisesRegex(SnapshotError, "not strict JSON"):
            self.export()
        self.assertEqual(self.generation_in_db(), 1)

    def test_stored_overflow_number_fails_the_export(self):
        self.approve()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("""UPDATE capabilities SET manifest_json=replace(manifest_json, '"max_cost_per_call_usd":0', '"max_cost_per_call_usd":1e400')""")
        with self.assertRaisesRegex(SnapshotError, "not strict JSON"):
            self.export()
        self.assertIsNone(self.generation_in_db())

    def test_existing_manifest_hashes_are_unchanged_by_allow_nan_false(self):
        limits = dict(EXAMPLE["limits"], max_cost_per_call_usd=0.25)
        schema = {"type": "object", "properties": {"t": {"type": "number", "minimum": 0.5, "maximum": -0.0}}}
        self.approve(limits=limits, input_schema=schema)
        (entry,) = self.export()["capabilities"]
        self.assertEqual(entry["manifest_sha256"], self.registry.get("weather.current.read")["manifest_sha256"])

    def test_canonical_refuses_non_finite_numbers(self):
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(bad=bad), self.assertRaisesRegex(SnapshotError, "Non-finite"):
                cs.canonical({"limits": {"max_cost_per_call_usd": bad}})
        self.assertEqual(cs.canonical({"b": 0.25, "a": -0.0}), b'{"a":-0.0,"b":0.25}')

    def test_stored_non_finite_number_fails_the_export(self):
        self.approve()
        self.export()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("""UPDATE capabilities SET manifest_json=replace(manifest_json, '"max_cost_per_call_usd":0', '"max_cost_per_call_usd":NaN')""")
        with self.assertRaises(SnapshotError):
            self.export()
        self.assertEqual(self.generation_in_db(), 1)


class VerifyTests(Base):
    def setUp(self):
        super().setUp()
        self.approve()
        self.approve("weather.zz.read")
        self.valid = self.export()

    def fresh(self):
        return copy.deepcopy(self.valid)

    def refuse(self, snapshot, message=None, *, rehashed=True):
        data = as_bytes(rehash(snapshot) if rehashed else snapshot)
        if message:
            with self.assertRaisesRegex(SnapshotError, message):
                verify_snapshot(data)
        else:
            with self.assertRaises(SnapshotError):
                verify_snapshot(data)

    def test_valid_snapshot_passes(self):
        self.assertEqual(verify_snapshot(serialize(self.valid)), self.valid)

    def test_wrong_format(self):
        s = self.fresh()
        s["format"] = "kaliv-nexus-capability-snapshot/v1"
        self.refuse(s, "format")

    def test_missing_or_extra_top_level_field(self):
        for key in ("source_id", "generation", "generated_at", "execution", "source", "capabilities"):
            with self.subTest(missing=key):
                s = self.fresh()
                del s[key]
                self.refuse(s, "exactly the keys")
        s = self.fresh()
        s["tools"] = []
        self.refuse(s, "exactly the keys")

    def test_invalid_source_id(self):
        u = self.valid["source_id"]
        for bad in (None, "", "not-a-uuid", u.upper(), "{" + u + "}", u.replace("-", ""), 7):
            with self.subTest(bad=bad):
                s = self.fresh()
                s["source_id"] = bad
                self.refuse(s, "source_id")

    def test_invalid_generation(self):
        for bad in (True, False, 0, -1, 7.5, 7.0, "7", None):
            with self.subTest(bad=bad):
                s = self.fresh()
                s["generation"] = bad
                self.refuse(s, "generation")

    def test_invalid_generated_at(self):
        for bad in ("2026-12-19T15:00:00", "2026-12-19T15:00:00+00:00", "2026-02-30T10:00:00Z",
                    "2026-12-19T24:00:00Z", "2026-12-19T15:00:00.5Z", "2026-12-19 15:00:00Z", None, 0):
            with self.subTest(bad=bad):
                s = self.fresh()
                s["generated_at"] = bad
                self.refuse(s, "generated_at")

    def test_execution_must_be_exactly_none(self):
        for bad in ("NONE", "execute", "", None, False, 0, ["none"]):
            with self.subTest(bad=bad):
                s = self.fresh()
                s["execution"] = bad
                self.refuse(s, "execution")

    def test_invalid_source(self):
        for bad in ({"registry": "other", "nexus_commit": COMMIT}, {"registry": "persistent_registry", "nexus_commit": "abc"},
                    {"registry": "persistent_registry"}, {"registry": "persistent_registry", "nexus_commit": COMMIT, "x": 1}):
            with self.subTest(bad=bad):
                s = self.fresh()
                s["source"] = bad
                self.refuse(s, "source")

    def test_tampered_snapshot_hash(self):
        s = self.fresh()
        s["generation"] += 1
        self.refuse(s, "snapshot_sha256 does not match", rehashed=False)
        s = self.fresh()
        s["snapshot_sha256"] = "A" * 64
        self.refuse(s, "64 lowercase hex", rehashed=False)

    def test_tampered_manifest_with_stale_manifest_hash(self):
        s = self.fresh()
        s["capabilities"][0]["manifest"]["display_name"] = "Something else"
        self.refuse(s, "manifest_sha256 does not match")

    def test_tampered_manifest_with_recomputed_hash_is_bound_to_another_review(self):
        s = self.fresh()
        entry = s["capabilities"][0]
        entry["manifest"]["display_name"] = "Something else"
        entry["manifest_sha256"] = cs._sha256(entry["manifest"])
        self.refuse(s, "another manifest")

    def test_capability_id_must_match_manifest(self):
        s = self.fresh()
        s["capabilities"][0]["capability_id"] = "weather.aaa.read"
        self.refuse(s, "manifest.capability_id")

    def test_duplicate_and_unsorted_ids(self):
        s = self.fresh()
        s["capabilities"][1] = copy.deepcopy(s["capabilities"][0])
        self.refuse(s, "unique and sorted")
        s = self.fresh()
        s["capabilities"].reverse()
        self.refuse(s, "unique and sorted")

    def test_lifecycle_must_be_disabled(self):
        for bad in ("revoked", "enabled", None):
            with self.subTest(bad=bad):
                s = self.fresh()
                s["capabilities"][0]["lifecycle_status"] = bad
                self.refuse(s, "lifecycle_status")

    def test_review_must_be_approved(self):
        for bad in ("rejected", "APPROVED", None):
            with self.subTest(bad=bad):
                s = self.fresh()
                s["capabilities"][0]["review"]["decision"] = bad
                self.refuse(s, "decision")

    def test_review_fields(self):
        cases = [("review_id", True, "review_id"), ("review_id", 0, "review_id"), ("review_id", "1", "review_id"),
                 ("reviewer", " ", "reviewer"), ("reviewer", None, "reviewer"), ("occurred_at", "", "occurred_at")]
        for key, bad, message in cases:
            with self.subTest(key=key, bad=bad):
                s = self.fresh()
                s["capabilities"][0]["review"][key] = bad
                self.refuse(s, message)
        s = self.fresh()
        s["capabilities"][0]["review"]["reason"] = "extra"
        self.refuse(s, "exactly the keys")

    def test_extra_or_missing_entry_field(self):
        s = self.fresh()
        s["capabilities"][0]["executable"] = False
        self.refuse(s, "exactly the keys")
        s = self.fresh()
        del s["capabilities"][0]["review"]
        self.refuse(s, "exactly the keys")

    def test_manifest_failing_v0_1(self):
        s = self.fresh()
        entry = s["capabilities"][0]
        entry["manifest"]["enabled_by_default"] = True
        entry["manifest_sha256"] = entry["review"]["manifest_sha256"] = cs._sha256(entry["manifest"])
        self.refuse(s, "fails v0.1")

    def test_duplicate_json_key(self):
        data = serialize(self.valid)
        self.assertTrue(data.startswith(b'{"capabilities"'))
        with self.assertRaisesRegex(SnapshotError, "Duplicate JSON key"):
            verify_snapshot(b'{"execution":"none",' + data[1:])

    def test_non_finite_tokens_and_overflow(self):
        data = serialize(self.valid)
        target = b'"generation":%d' % self.valid["generation"]
        self.assertIn(target, data)
        for token in (b"NaN", b"Infinity", b"-Infinity", b"1e400", b"-1e400"):
            with self.subTest(token=token), self.assertRaisesRegex(SnapshotError, "Non-finite"):
                verify_snapshot(data.replace(target, b'"generation":' + token))

    def test_non_finite_numbers_deep_in_the_manifest_schemas(self):
        for field in ("input_schema", "output_schema"):
            s = self.fresh()
            entry = s["capabilities"][0]
            entry["manifest"][field]["properties"]["deep"] = {"type": "number", "maximum": 424242.5}
            entry["manifest_sha256"] = entry["review"]["manifest_sha256"] = cs._sha256(entry["manifest"])
            data = as_bytes(rehash(s))
            verify_snapshot(data)  # the finite version is valid
            for token in (b"1e400", b"-1e400", b"NaN", b"Infinity", b"-Infinity"):
                with self.subTest(field=field, token=token), self.assertRaisesRegex(SnapshotError, "Non-finite"):
                    verify_snapshot(data.replace(b"424242.5", token))

    def test_not_bytes_not_utf8_not_json_not_object(self):
        for bad, message in ((serialize(self.valid).decode(), "bytes"), (b"\xff\xfe", "UTF-8"),
                             (b"{", "valid JSON"), (b"[]", "exactly the keys")):
            with self.subTest(bad=bad[:8]), self.assertRaisesRegex(SnapshotError, message):
                verify_snapshot(bad)


class CliTests(Base):
    def run_cli(self, main, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = main(argv)
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def test_export_then_verify(self):
        self.approve()
        out = Path(self.tmp.name) / "snapshot.json"
        code, stdout, _ = self.run_cli(export_main, ["--database", self.db, "--nexus-commit", COMMIT, "--output", str(out)])
        self.assertEqual(code, 0)
        self.assertIn("generation=1 capabilities=1", stdout)
        self.assertEqual(out.stat().st_mode & 0o777, 0o600)
        code, stdout, _ = self.run_cli(verify_main, [str(out)])
        self.assertEqual(code, 0)
        self.assertIn("VALID", stdout)
        self.assertIn("not proof of origin", stdout)

    def test_export_never_overwrites_and_reports_the_unused_generation(self):
        out = Path(self.tmp.name) / "snapshot.json"
        out.write_text("keep")
        code, _, stderr = self.run_cli(export_main, ["--database", self.db, "--nexus-commit", COMMIT, "--output", str(out)])
        self.assertEqual(code, 1)
        self.assertIn("generation 1 unused", stderr)
        self.assertEqual(out.read_text(), "keep")

    def test_export_requires_an_existing_database(self):
        missing = str(Path(self.tmp.name) / "missing.sqlite3")
        code, _, _ = self.run_cli(export_main, ["--database", missing, "--nexus-commit", COMMIT, "--output", str(Path(self.tmp.name) / "s.json")])
        self.assertEqual(code, 1)
        self.assertFalse(Path(missing).exists())

    def test_export_cli_refuses_an_invalid_busy_timeout(self):
        for bad in ("nan", "-1", "1e9"):
            with self.subTest(bad=bad):
                code, _, stderr = self.run_cli(export_main, ["--database", self.db, "--nexus-commit", COMMIT,
                                                             "--output", str(Path(self.tmp.name) / f"s{bad}.json"), "--busy-timeout", bad])
                self.assertEqual(code, 1)
                self.assertIn("busy_timeout", stderr)

    def test_verify_refuses_a_tampered_file(self):
        self.approve()
        out = Path(self.tmp.name) / "snapshot.json"
        self.run_cli(export_main, ["--database", self.db, "--nexus-commit", COMMIT, "--output", str(out)])
        out.write_bytes(out.read_bytes().replace(b'"execution":"none"', b'"execution":"execute"'))
        code, _, stderr = self.run_cli(verify_main, [str(out)])
        self.assertEqual(code, 1)
        self.assertIn("REFUSED", stderr)


class NoExecutionPathTests(unittest.TestCase):
    def test_snapshot_modules_import_no_network_or_execution_code(self):
        forbidden = {"socket", "http", "urllib", "requests", "httpx", "subprocess", "nexus"}
        for name in ("capability_snapshot", "export_capability_snapshot", "verify_capability_snapshot"):
            tree = ast.parse((ROOT / "scripts" / f"{name}.py").read_text(encoding="utf-8"))
            imported = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported |= {alias.name.split(".")[0] for alias in node.names}
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.add(node.module.split(".")[0])
            with self.subTest(module=name):
                self.assertEqual(imported & forbidden, set())


if __name__ == "__main__":
    unittest.main()
