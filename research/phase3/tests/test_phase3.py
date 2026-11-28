"""Phase 3 pipeline tests: freezing, schedules, batches, registry, summary/report."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import phase3_pipeline as p3
import phase2_entry as p2

HERE = Path(__file__).resolve().parent.parent
D = Decimal


def copy_fixture(folder: Path):
    (folder / "fixtures").mkdir(parents=True, exist_ok=True)
    for name in ("prices.json", "calendar.json"):
        shutil.copy(HERE / "fixtures" / name, folder / "fixtures" / name)
    return json.loads((HERE / "manifest.json").read_text(encoding="utf-8"))


def write_manifest(folder: Path, manifest, name="manifest.json"):
    path = folder / name
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


class ManifestTests(unittest.TestCase):
    def test_valid_manifest_freezes_digests(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            manifest = copy_fixture(folder)
            path = write_manifest(folder, manifest)
            frozen = p3.validate_manifest(json.loads(path.read_text(encoding="utf-8")), folder)
        self.assertEqual(frozen["schema"], p3.SCHEMA_MANIFEST)

    def test_wrong_digest_is_refused(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            manifest = copy_fixture(folder)
            manifest["dataset"]["sha256"] = "0" * 64
            path = write_manifest(folder, manifest)
            with self.assertRaises(p3.ManifestError):
                p3.run_batch(path, folder / "runs")

    def test_duplicate_experiment_ids_are_refused(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            manifest = copy_fixture(folder)
            manifest["experiments"].append(dict(manifest["experiments"][0]))
            path = write_manifest(folder, manifest)
            with self.assertRaises(p3.ManifestError):
                p3.run_batch(path, folder / "runs")

    def test_non_synthetic_dataset_is_refused(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            manifest = copy_fixture(folder)
            manifest["dataset"]["kind"] = "sqlite"
            path = write_manifest(folder, manifest)
            with self.assertRaises(p3.ManifestError):
                p3.run_batch(path, folder / "runs")


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.calendar = json.loads((HERE / "fixtures" / "calendar.json").read_text(encoding="utf-8"))
        self.window = set(self.calendar)

    def test_weekly_uses_every_week_end(self):
        days = p3.build_schedule(self.calendar, self.window, "weekly", "2025-01-06", D("5000"))
        self.assertEqual(len(days), 6)

    def test_biweekly_uses_the_second_week_of_each_anchored_pair(self):
        days = p3.build_schedule(self.calendar, self.window, "biweekly", "2025-01-06", D("5000"))
        self.assertEqual(sorted(days), ["2025-01-17", "2025-01-31", "2025-02-14"])

    def test_biweekly_does_not_close_a_truncated_window_early(self):
        truncated = set(self.calendar[:12])          # ends mid third week
        days = p3.build_schedule(self.calendar, truncated, "biweekly", "2025-01-06", D("5000"))
        self.assertEqual(sorted(days), ["2025-01-17"])

    def test_biweekly_anchor_can_cross_a_year(self):
        calendar = ["2024-12-23", "2024-12-24", "2024-12-25", "2024-12-26", "2024-12-27",
                    "2024-12-30", "2024-12-31", "2025-01-01", "2025-01-02", "2025-01-03"]
        days = p3.build_schedule(calendar, set(calendar), "biweekly", "2024-12-23", D("5000"))
        self.assertEqual(sorted(days), ["2025-01-03"])

    def test_invalid_cadence_really_fails(self):
        with self.assertRaises(p3.PipelineError) as ctx:
            p3.build_schedule(self.calendar, self.window, "invalid-for-test", "2025-01-06", D("5000"))
        self.assertIn("INVALID_CADENCE", str(ctx.exception))


class BatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(dir=HERE)
        cls.folder = Path(cls.tmp.name)
        manifest = copy_fixture(cls.folder)
        cls.manifest_path = write_manifest(cls.folder, manifest)
        cls.summary = p3.run_batch(cls.manifest_path, cls.folder / "runs")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_status_reflects_the_expected_failure(self):
        self.assertEqual(self.summary["status"], "COMPLETED_WITH_FAILURES")

    def test_failed_experiment_has_a_receipt_but_no_ledger(self):
        failed = [e for e in self.summary["experiments"] if e["status"] == "FAILED"]
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["error"]["code"], "INVALID_CADENCE")
        self.assertIsNone(failed[0]["metrics"])
        self.assertIsNone(failed[0]["ledger_path"])

    def test_both_successes_share_one_set_of_benchmarks(self):
        ids = [e["id"] for e in self.summary["experiments"] if e["status"] == "SUCCEEDED"]
        self.assertEqual(len(ids), 2)
        self.assertEqual([b["id"] for b in self.summary["benchmarks"]], ["fixed_hold", "cash"])

    def test_summary_has_the_fixed_fields(self):
        for key in ("schema", "batch_id", "status", "manifest_sha256", "baseline_commit",
                    "snapshot_sha256", "calendar_sha256", "replay_of", "experiments", "benchmarks"):
            self.assertIn(key, self.summary)
        self.assertEqual(self.summary["schema"], p3.SCHEMA_SUMMARY)

    def test_biweekly_trades_less_than_weekly(self):
        weekly = next(e for e in self.summary["experiments"] if e["id"] == "weekly-top2")
        biweekly = next(e for e in self.summary["experiments"] if e["id"] == "biweekly-top2")
        self.assertLess(biweekly["metrics"]["trades"], weekly["metrics"]["trades"])
        self.assertLess(D(biweekly["metrics"]["fees"]), D(weekly["metrics"]["fees"]))

    def test_report_and_summary_come_from_the_same_stats(self):
        batch_dir = self.folder / "runs" / self.summary["batch_id"]
        report = (batch_dir / "report.md").read_text(encoding="utf-8")
        weekly = next(e for e in self.summary["experiments"] if e["id"] == "weekly-top2")
        self.assertIn(weekly["metrics"]["end_nav"], report)
        self.assertIn(str(weekly["execution_stats"]["budget_rejected_buy_legs"]), report)

    def test_registry_entry_is_append_only_and_unsealed(self):
        registry = self.folder / "runs" / "registry"
        entry = json.loads((registry / f"{self.summary['batch_id']}.json").read_text(encoding="utf-8"))
        self.assertFalse(entry["sealed"])
        self.assertEqual(entry["status"], self.summary["status"])

    def test_duplicate_batch_id_cannot_reuse_the_directory(self):
        batch_dir = self.folder / "runs" / self.summary["batch_id"]
        self.assertTrue(batch_dir.is_dir())
        with self.assertRaises(p3.PipelineError):
            p3.reserve_batch(self.folder / "runs", self.summary["batch_id"])

    def test_batch_path_cannot_escape_the_root(self):
        with self.assertRaises(p3.PipelineError):
            p3.reserve_batch(self.folder / "runs", "../escape")

    def test_formal_publish_is_denied_by_default(self):
        with self.assertRaises(p3.PublishDenied):
            p3.publish(self.folder / "runs" / self.summary["batch_id"],
                       self.folder / "runs" / "registry")

    def test_rerun_gets_a_new_batch_with_the_same_economics(self):
        again = p3.run_batch(self.manifest_path, self.folder / "runs", replay_of=self.summary["batch_id"])
        self.assertNotEqual(again["batch_id"], self.summary["batch_id"])
        self.assertEqual(again["replay_of"], self.summary["batch_id"])
        for first, second in zip(self.summary["experiments"], again["experiments"]):
            self.assertEqual(first["status"], second["status"])
            if first["metrics"]:
                self.assertEqual(first["metrics"], second["metrics"])

    def test_per_experiment_stats_do_not_double_count(self):
        for exp in self.summary["experiments"]:
            if exp["status"] != "SUCCEEDED":
                continue
            stats = exp["execution_stats"]
            self.assertGreaterEqual(stats["close_budget_observations"], 1)
            self.assertLessEqual(stats["target_gap_sessions"], stats["close_budget_observations"])


class CrashTests(unittest.TestCase):
    def test_interrupted_batch_leaves_evidence_but_no_registry_entry(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            root = folder / "runs"
            batch = p3.reserve_batch(root, "p3-interrupted-demo")
            p3.exclusive_write(batch / "manifest.json", b"{}")
            # the process dies before sealing: no registry entry exists
            self.assertFalse((root / "registry" / "p3-interrupted-demo.json").exists())
            self.assertTrue((batch / "manifest.json").is_file())
            # a rerun must use a new id, never resume in place
            with self.assertRaises(p3.PipelineError):
                p3.reserve_batch(root, "p3-interrupted-demo")


class NaturalWeekTests(unittest.TestCase):
    def test_closed_week_skips_the_pair_without_shifting_the_phase(self):
        # weeks: 0 and 1 open, week 2 fully closed, week 3 open, anchored Monday
        calendar = ([f"2025-01-{d:02d}" for d in range(6, 11)] +
                    [f"2025-01-{d:02d}" for d in range(13, 18)] +
                    [f"2025-01-{d:02d}" for d in range(27, 32)] +      # week 2 closed
                    [f"2025-02-{d:02d}" for d in range(3, 8)])
        days = p3.build_schedule(calendar, set(calendar), "biweekly", "2025-01-06")
        self.assertEqual(sorted(days), ["2025-01-17", "2025-01-31"])

    def test_anchor_must_be_a_monday(self):
        calendar = json.loads((HERE / "fixtures" / "calendar.json").read_text(encoding="utf-8"))
        with self.assertRaises(p3.PipelineError) as ctx:
            p3.build_schedule(calendar, set(calendar), "biweekly", "2025-01-07")
        self.assertIn("ANCHOR_NOT_MONDAY", str(ctx.exception))


class PathIsolationTests(unittest.TestCase):
    def _manifest(self, folder, **changes):
        manifest = copy_fixture(folder)
        manifest["dataset"].update(changes)
        return manifest

    def test_absolute_path_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            manifest = copy_fixture(folder)
            manifest["dataset"]["path"] = str((folder / "fixtures" / "prices.json").resolve())
            with self.assertRaises(p3.ManifestError):
                p3.run_batch(write_manifest(folder, manifest), folder / "runs")

    def test_parent_escape_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            manifest = copy_fixture(folder)
            manifest["dataset"]["path"] = "../outside/prices.json"
            with self.assertRaises(p3.ManifestError):
                p3.run_batch(write_manifest(folder, manifest), folder / "runs")

    def test_symlinked_input_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            manifest = copy_fixture(folder)
            link = folder / "fixtures" / "link.json"
            try:
                link.symlink_to(folder / "fixtures" / "prices.json")
            except OSError:
                self.skipTest("symlinks unavailable")
            manifest["dataset"]["path"] = "fixtures/link.json"
            manifest["dataset"]["sha256"] = p3.sha256_file(link)
            with self.assertRaises(p3.ManifestError):
                p3.run_batch(write_manifest(folder, manifest), folder / "runs")

    def test_alias_of_the_same_file_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            manifest = copy_fixture(folder)
            manifest["dataset"]["calendar_path"] = manifest["dataset"]["path"]
            manifest["dataset"]["calendar_sha256"] = manifest["dataset"]["sha256"]
            with self.assertRaises(p3.ManifestError):
                p3.run_batch(write_manifest(folder, manifest), folder / "runs")

    def test_reserved_windows_name_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            manifest = copy_fixture(folder)
            manifest["experiments"][0]["id"] = "CON"
            with self.assertRaises(p3.ManifestError):
                p3.run_batch(write_manifest(folder, manifest), folder / "runs")


class ArtifactTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(dir=HERE)
        cls.folder = Path(cls.tmp.name)
        manifest = copy_fixture(cls.folder)
        cls.manifest_path = write_manifest(cls.folder, manifest)
        cls.summary = p3.run_batch(cls.manifest_path, cls.folder / "runs")
        cls.batch = cls.folder / "runs" / cls.summary["batch_id"]

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_manifest_sha_matches_the_frozen_bytes(self):
        blob = (self.batch / "manifest.json").read_bytes()
        self.assertEqual(p3.hashlib.sha256(blob).hexdigest(), self.summary["manifest_sha256"])

    def test_baseline_commit_is_the_sealed_commit(self):
        self.assertEqual(self.summary["baseline_commit"],
                         "26d7648f499cf8176760ae653089b3f887862640")

    def test_each_experiment_config_records_its_own_cadence(self):
        for item in self.summary["experiments"]:
            config = json.loads((self.batch / "experiments" / item["id"] / "config.json")
                                .read_text(encoding="utf-8"))
            self.assertEqual(config["experiment"]["cadence"], item["cadence"])
            self.assertEqual(config["experiment"]["id"], item["id"])

    def test_failed_config_keeps_the_bad_value_and_receipt_code(self):
        receipt = json.loads((self.batch / "experiments" / "intentional-failure" / "receipt.json")
                             .read_text(encoding="utf-8"))
        self.assertEqual(receipt["error"]["code"], "INVALID_CADENCE")
        config = json.loads((self.batch / "experiments" / "intentional-failure" / "config.json")
                            .read_text(encoding="utf-8"))
        self.assertEqual(config["experiment"]["cadence"], "invalid-for-test")

    def test_cash_and_fixed_benchmarks_have_ledger_and_receipt(self):
        for name in ("cash", "fixed_hold"):
            base = self.batch / "benchmarks" / name
            self.assertTrue((base / "receipt.json").is_file(), name)
            if name == "fixed_hold":
                self.assertTrue((base / "ledger.json").is_file())

    def test_config_sha_binds_the_written_file(self):
        for item in self.summary["experiments"]:
            blob = (self.batch / "experiments" / item["id"] / "config.json").read_bytes()
            self.assertEqual(p3.hashlib.sha256(blob).hexdigest(), item["config_sha256"])


class HaltClassificationTests(unittest.TestCase):
    def _dataset(self, folder, rows, events, cash="10000", budget="10000", per="2000"):
        data = folder / "data.json"
        sessions = sorted({r["session"] for r in rows})
        data.write_text(json.dumps({"sessions": sessions, "rows": rows}), encoding="utf-8")
        calendar_path = folder / "calendar.json"
        calendar_path.write_text(json.dumps(sessions), encoding="utf-8")
        track = {"name": "t", "kind": "raw", "source": "synthetic",
                 "snapshot_version": "v1", "available_at": "close"}
        cfg = {"schema": p2.SCHEMA, "symbols": ["A", "B", "C", "D"], "mode": "per_symbol",
               "default_direction_state": "assumed_open", "initial_cash": cash,
               "portfolio_budget": budget, "per_symbol_budget": per, "fee_rate": "0",
               "calendar": sessions, "window": {"first": sessions[0], "last": sessions[-1]},
               "tracks": {"signal": dict(track), "execution": dict(track)},
               "data": {"kind": "json", "path": str(data)},
               "expected": {"data_sha256": p3.sha256_file(data)}, "events": events}
        return cfg, p2.build_dataset(cfg)

    def test_first_time_halted_buy_counts_as_halt_not_other(self):
        weeks = [["2025-01-06", "2025-01-07"], ["2025-01-13", "2025-01-14"]]
        sessions = [d for w in weeks for d in w]
        rows = []
        for day in sessions:
            for symbol in "ABCD":
                if symbol == "A" and day == weeks[1][0]:
                    continue
                close = 1050 if (symbol == "A" and day == weeks[0][1]) else 1000
                rows.append({"symbol": symbol, "session": day, "open_milli": 1000, "close_milli": close})
        events = [{"symbol": "A", "session": weeks[1][0], "can_buy": False, "can_sell": False,
                   "reason": "synthetic halt", "basis": "synthetic",
                   "open_valid_at": "session_open", "missing_bar": True, "stale_ok": True}]
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            cfg, ds = self._dataset(folder, rows, events)
            result = p3.run_experiment(cfg, ds, {weeks[0][1]}, D("0"))
        stats = result["stats"]
        self.assertEqual(stats["halt_blocked_buy_legs"], 1)
        self.assertEqual(stats["other_blocked_legs"], 0)
        self.assertEqual(stats["cash_rejected_buy_legs"], 0)
        self.assertEqual(stats["budget_rejected_buy_legs"], 0)

    def test_held_halted_sell_counts_as_halt_not_other(self):
        weeks = [["2025-01-06", "2025-01-07"], ["2025-01-13", "2025-01-14"],
                 ["2025-01-20", "2025-01-21"]]
        sessions = [d for w in weeks for d in w]
        rows = []
        for day in sessions:
            for symbol in "ABCD":
                if symbol == "A" and day == weeks[2][0]:
                    continue
                close = 1000
                if symbol in "AB" and day >= weeks[0][1]:
                    close = 1200
                if symbol in "CD" and day == weeks[1][1]:
                    close = 1300 if symbol == "C" else 1250
                rows.append({"symbol": symbol, "session": day, "open_milli": 1000, "close_milli": close})
        events = [{"symbol": "A", "session": weeks[2][0], "can_buy": False, "can_sell": False,
                   "reason": "synthetic halt", "basis": "synthetic",
                   "open_valid_at": "session_open", "missing_bar": True, "stale_ok": True}]
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            cfg, ds = self._dataset(folder, rows, events)
            result = p3.run_experiment(cfg, ds, {weeks[0][1], weeks[1][1]}, D("0"))
        stats = result["stats"]
        self.assertEqual(stats["halt_blocked_sell_legs"], 1)
        self.assertEqual(stats["other_blocked_legs"], 0)

    def test_cash_shortfall_counts_as_cash_not_halt(self):
        sessions = ["2025-01-06", "2025-01-07", "2025-01-08"]
        rows = [{"symbol": s, "session": d, "open_milli": 1000, "close_milli": 1000}
                for s in "ABCD" for d in sessions]
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            cfg, ds = self._dataset(folder, rows, [], cash="150", budget="10000", per="100")
            result = p3.run_experiment(cfg, ds, {"2025-01-07"}, D("0"))
        stats = result["stats"]
        self.assertEqual(stats["cash_rejected_buy_legs"], 1)
        self.assertEqual(stats["budget_rejected_buy_legs"], 0)
        self.assertEqual(stats["other_blocked_legs"], 0)


class RegistryAtomicityTests(unittest.TestCase):
    def test_registry_entry_publication_never_replaces_an_existing_entry(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            target = folder / "example.json"
            p3.publish_registry_entry(target, b'{"writer":"first"}\n')
            with self.assertRaises(p3.PipelineError):
                p3.publish_registry_entry(target, b'{"writer":"second"}\n')
            self.assertEqual(target.read_bytes(), b'{"writer":"first"}\n')

    def test_two_processes_registry_race_keeps_the_first_entry(self):
        child = (
            "import sys\n"
            "sys.path.insert(0, r'" + str(HERE) + "')\n"
            "import phase3_pipeline as p3\n"
            "from pathlib import Path\n"
            "try:\n"
            "    p3.publish_registry_entry(Path(r'ROOT') / 'e.json', ('{\"w\":\"' + sys.argv[1] + '\"}').encode())\n"
            "    print('won')\n"
            "except Exception as exc:\n"
            "    print('lost:' + type(exc).__name__)\n")
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            procs = [subprocess.Popen([sys.executable, "-B", "-c", child.replace("ROOT", str(folder)), tag],
                                      stdout=subprocess.PIPE, text=True) for tag in ("one", "two")]
            outputs = [proc.communicate()[0].strip() for proc in procs]
            content = (folder / "e.json").read_bytes()
            created = (folder / "e.json").is_file()
        self.assertEqual(sum(1 for line in outputs if line == "won"), 1, outputs)
        self.assertTrue(created)
        self.assertIn(content, (b'{"w":"one"}', b'{"w":"two"}'))


class LinkComponentTests(unittest.TestCase):
    def test_reparse_component_is_rejected_before_resolution(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            (folder / "fixtures").mkdir()
            (folder / "fixtures" / "prices.json").write_text("{}", encoding="utf-8")
            original = p3._is_link
            p3._is_link = lambda path: path.name == "fixtures"
            try:
                with self.assertRaises(p3.ManifestError):
                    p3.resolve_input(folder, "fixtures/prices.json")
            finally:
                p3._is_link = original


class BaselineAnchorTests(unittest.TestCase):
    def test_baseline_comes_from_the_pinned_anchor(self):
        commit, files = p3.baseline_commit("Phase-2-Complete", HERE)
        self.assertEqual(commit, "26d7648f499cf8176760ae653089b3f887862640")
        self.assertTrue(files)

    def test_unknown_baseline_is_rejected(self):
        with self.assertRaises(p3.ManifestError):
            p3.baseline_commit("Not-A-Baseline", HERE)


class SummaryContractTests(unittest.TestCase):
    def _valid(self):
        return {"schema": p3.SCHEMA_SUMMARY, "batch_id": "b1", "status": "COMPLETED",
                "manifest_sha256": "a" * 64, "baseline_commit": "b" * 40,
                "snapshot_sha256": "c" * 64, "calendar_sha256": "d" * 64,
                "replay_of": None,
                "experiments": [{"id": "e", "status": "SUCCEEDED", "cadence": "weekly",
                                 "expected_failure": False, "error": None,
                                 "config_sha256": "e" * 64, "ledger_sha256": "f" * 64,
                                 "receipt_path": "experiments/e/receipt.json",
                                 "ledger_path": "experiments/e/ledger.json",
                                 "metrics": {"sessions": 3, "trades": 2, "fees": "0.10",
                                             "turnover": "100.00", "end_nav": "1000.00",
                                             "max_drawdown_pct": "0.0000"},
                                 "execution_stats": {"budget_rejected_buy_legs": 0,
                                                     "cash_rejected_buy_legs": 0,
                                                     "halt_blocked_buy_legs": 0,
                                                     "halt_blocked_sell_legs": 0,
                                                     "other_blocked_legs": 0,
                                                     "atomic_skipped_sessions": 0},
                                 "deviation": {"target_gap_sessions": 0,
                                               "budget_reference_yuan": "1000",
                                               "close_budget_observations": 1,
                                               "mean_abs_close_budget_gap_yuan": None,
                                               "max_abs_close_budget_gap_yuan": None,
                                               "close_above_budget_sessions": 0}}],
                "benchmarks": [{"id": "cash", "status": "SUCCEEDED", "cadence": None,
                                "expected_failure": False, "error": None,
                                "config_sha256": "a" * 64, "ledger_sha256": "b" * 64,
                                "receipt_path": "benchmarks/cash/receipt.json",
                                "ledger_path": "benchmarks/cash/ledger.json",
                                "metrics": {"sessions": 3, "trades": 0, "fees": "0.00",
                                            "turnover": "0.00", "end_nav": "1000.00",
                                            "max_drawdown_pct": "0.0000"},
                                "execution_stats": None, "deviation": None}]}

    def test_valid_summary_passes(self):
        p3.validate_summary(self._valid())

    def test_failed_entry_with_metrics_is_rejected(self):
        summary = self._valid()
        summary["experiments"][0].update({"status": "FAILED",
                                          "error": {"code": "X", "message": "m"}})
        with self.assertRaises(p3.ManifestError):
            p3.validate_summary(summary)

    def test_wrong_metric_type_is_rejected(self):
        summary = self._valid()
        summary["experiments"][0]["metrics"]["trades"] = "two"
        with self.assertRaises(p3.ManifestError):
            p3.validate_summary(summary)

    def test_absolute_artifact_path_is_rejected(self):
        summary = self._valid()
        summary["experiments"][0]["receipt_path"] = "C:/tmp/receipt.json"
        with self.assertRaises(p3.ManifestError):
            p3.validate_summary(summary)

    def test_completed_batch_with_a_failure_is_rejected(self):
        summary = self._valid()
        summary["experiments"].append({"id": "bad", "status": "FAILED", "cadence": "x",
                                       "expected_failure": True,
                                       "error": {"code": "X", "message": "m"},
                                       "config_sha256": "a" * 64, "ledger_sha256": None,
                                       "receipt_path": "experiments/bad/receipt.json",
                                       "ledger_path": None, "metrics": None,
                                       "execution_stats": None, "deviation": None})
        with self.assertRaises(p3.ManifestError):
            p3.validate_summary(summary)


class SingleReadTests(unittest.TestCase):
    def test_manifest_is_parsed_from_the_hashed_bytes_only(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            manifest = copy_fixture(folder)
            path = write_manifest(folder, manifest)
            blob = path.read_bytes()
            original = p3.read_json
            p3.read_json = lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("second read"))
            try:
                summary = p3.run_batch(path, folder / "runs")
            finally:
                p3.read_json = original
            frozen = (folder / "runs" / summary["batch_id"] / "manifest.json").read_bytes()
            digest = summary["manifest_sha256"]
        self.assertEqual(digest, p3.hashlib.sha256(blob).hexdigest())
        self.assertEqual(frozen, blob)


class SummaryGapTests(unittest.TestCase):
    def _valid(self):
        return SummaryContractTests._valid(self)

    def test_deviation_amount_must_be_decimal_or_null(self):
        summary = self._valid()
        summary["experiments"][0]["deviation"]["max_abs_close_budget_gap_yuan"] = 12.3
        with self.assertRaises(p3.ManifestError):
            p3.validate_summary(summary)

    def test_deviation_gap_cannot_exceed_observations(self):
        summary = self._valid()
        summary["experiments"][0]["deviation"]["target_gap_sessions"] = 5
        summary["experiments"][0]["deviation"]["close_budget_observations"] = 2
        with self.assertRaises(p3.ManifestError):
            p3.validate_summary(summary)

    def test_failed_experiment_must_null_stats_and_deviation(self):
        summary = self._valid()
        summary["experiments"][0].update({"status": "FAILED",
                                          "error": {"code": "X", "message": "m"},
                                          "metrics": None, "ledger_sha256": None,
                                          "ledger_path": None})
        with self.assertRaises(p3.ManifestError):
            p3.validate_summary(summary)

    def test_succeeded_benchmark_needs_ledger_and_receipt(self):
        summary = self._valid()
        summary["benchmarks"][0]["ledger_sha256"] = None
        with self.assertRaises(p3.ManifestError):
            p3.validate_summary(summary)

    def test_omitted_benchmark_must_not_claim_metrics(self):
        summary = self._valid()
        summary["benchmarks"][0].update({"status": "OMITTED",
                                         "error": {"code": "OMITTED", "message": "none"}})
        with self.assertRaises(p3.ManifestError):
            p3.validate_summary(summary)


class IntegrityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(dir=HERE)
        cls.folder = Path(cls.tmp.name)
        manifest = copy_fixture(cls.folder)
        cls.summary = p3.run_batch(write_manifest(cls.folder, manifest), cls.folder / "runs")
        cls.batch = cls.folder / "runs" / cls.summary["batch_id"]
        cls.registry = cls.folder / "runs" / "registry"
        cls.trusted = cls.summary["integrity_sha256"]

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_normal_batch_verifies(self):
        report = p3.verify_batch(self.batch, self.registry, self.trusted)
        self.assertTrue(report["verified"])
        self.assertGreater(report["artifacts"], 10)

    def test_integrity_manifest_covers_every_artifact(self):
        integrity = json.loads((self.batch / "integrity.json").read_text(encoding="utf-8"))
        names = set(integrity["artifacts"])
        self.assertIn("manifest.json", names)
        self.assertIn("summary.json", names)
        self.assertIn("report.md", names)
        for item in self.summary["experiments"]:
            self.assertIn(f"experiments/{item['id']}/config.json", names)
            self.assertIn(f"experiments/{item['id']}/receipt.json", names)
            if item["status"] == "SUCCEEDED":
                self.assertIn(f"experiments/{item['id']}/ledger.json", names)

    def test_single_artifact_tamper_is_detected(self):
        target = self.batch / "report.md"
        original = target.read_bytes()
        target.write_bytes(original + b"tampered\n")
        try:
            with self.assertRaises(p3.PipelineError):
                p3.verify_batch(self.batch, self.registry, self.trusted)
        finally:
            target.write_bytes(original)

    def test_missing_artifact_is_detected(self):
        target = self.batch / "summary.json"
        original = target.read_bytes()
        target.unlink()
        try:
            with self.assertRaises(p3.PipelineError):
                p3.verify_batch(self.batch, self.registry, self.trusted)
        finally:
            target.write_bytes(original)

    def test_tampering_artifact_manifest_and_registry_still_fails_the_trusted_digest(self):
        ledger = next((self.batch / "experiments").glob("*/ledger.json"))
        original_ledger = ledger.read_bytes()
        integrity_path = self.batch / "integrity.json"
        original_integrity = integrity_path.read_bytes()
        entry_path = next(self.registry.glob("*.json"))
        original_entry = entry_path.read_bytes()
        try:
            ledger.write_bytes(original_ledger + b" ")
            integrity = json.loads(original_integrity)
            integrity["artifacts"][str(ledger.relative_to(self.batch)).replace("\\", "/")] = \
                p3.sha256_file(ledger)
            new_integrity = p3.canonical(integrity)
            integrity_path.write_bytes(new_integrity)
            entry = json.loads(original_entry)
            entry["integrity_sha256"] = p3.hashlib.sha256(new_integrity).hexdigest()
            entry_path.write_bytes(p3.canonical(entry))
            with self.assertRaises(p3.PipelineError):
                p3.verify_batch(self.batch, self.registry, self.trusted)
        finally:
            ledger.write_bytes(original_ledger)
            integrity_path.write_bytes(original_integrity)
            entry_path.write_bytes(original_entry)

    def test_verification_without_a_trusted_digest_still_checks_content(self):
        report = p3.verify_batch(self.batch, self.registry, None)
        self.assertTrue(report["verified"])


class RegistryClaimTests(unittest.TestCase):
    def test_registry_field_edit_alone_is_rejected_by_the_trusted_digest(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            manifest = copy_fixture(folder)
            summary = p3.run_batch(write_manifest(folder, manifest), folder / "runs")
            batch = folder / "runs" / summary["batch_id"]
            registry = folder / "runs" / "registry"
            entry_path = registry / f"{summary['batch_id']}.json"
            trusted = summary["integrity_sha256"]
            entry = json.loads(entry_path.read_text(encoding="utf-8"))
            entry["status"] = "OK"                      # business claim, not a hashed file
            entry_path.write_text(json.dumps(entry), encoding="utf-8")
            with self.assertRaises(p3.PipelineError):
                p3.verify_batch(batch, registry, trusted)

    def test_extra_file_in_the_batch_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            manifest = copy_fixture(folder)
            summary = p3.run_batch(write_manifest(folder, manifest), folder / "runs")
            batch = folder / "runs" / summary["batch_id"]
            registry = folder / "runs" / "registry"
            (batch / "extra.txt").write_text("unexpected", encoding="utf-8")
            with self.assertRaises(p3.PipelineError):
                p3.verify_batch(batch, registry, summary["integrity_sha256"])


class VerifyCliTests(unittest.TestCase):
    def _verify(self, batch, registry, trusted):
        return subprocess.run([sys.executable, "-B", str(HERE / "phase3_pipeline.py"),
                               "--verify", str(batch), "--registry", str(registry),
                               "--expected-integrity", trusted],
                              capture_output=True, text=True)

    def test_cli_rejects_a_single_registry_field_edit_against_the_trusted_digest(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            manifest = copy_fixture(folder)
            summary = p3.run_batch(write_manifest(folder, manifest), folder / "runs")
            batch = folder / "runs" / summary["batch_id"]
            registry = folder / "runs" / "registry"
            trusted = summary["integrity_sha256"]
            self.assertEqual(self._verify(batch, registry, trusted).returncode, 0)
            entry_path = registry / f"{summary['batch_id']}.json"
            entry = json.loads(entry_path.read_text(encoding="utf-8"))
            entry["status"] = "OK"
            entry_path.write_text(json.dumps(entry), encoding="utf-8")
            self.assertEqual(self._verify(batch, registry, trusted).returncode, 3)


class RuntimeIsolationTests(unittest.TestCase):
    def _run(self, folder, patch_target, patcher):
        manifest = copy_fixture(folder)
        path = write_manifest(folder, manifest)
        original = getattr(p3, patch_target)
        setattr(p3, patch_target, patcher(original))
        try:
            summary = p3.run_batch(path, folder / "runs")
        finally:
            setattr(p3, patch_target, original)
        return summary, folder / "runs"

    def _assert_isolated(self, summary, runs, failing_id, expected_code):
        failed = {e["id"]: e for e in summary["experiments"] if e["status"] == "FAILED"}
        self.assertIn(failing_id, failed)
        self.assertEqual(failed[failing_id]["error"]["code"], expected_code)
        self.assertIsNone(failed[failing_id]["ledger_path"])
        self.assertEqual(failed["intentional-failure"]["error"]["code"], "INVALID_CADENCE")
        self.assertEqual(set(failed), {failing_id, "intentional-failure"})
        batch = runs / summary["batch_id"]
        self.assertFalse((batch / "experiments" / failing_id / "ledger.json").exists())
        self.assertTrue((batch / "experiments" / failing_id / "receipt.json").is_file())
        for exp in summary["experiments"]:
            if exp["id"] in (failing_id, "intentional-failure"):
                continue
            self.assertEqual(exp["status"], "SUCCEEDED")
            self.assertTrue((batch / "experiments" / exp["id"] / "ledger.json").is_file())
        self.assertEqual(summary["status"], "FAILED")     # unexpected failure
        self.assertTrue((batch / "summary.json").is_file())
        self.assertTrue((batch / "report.md").is_file())
        self.assertTrue((runs / "registry" / f"{summary['batch_id']}.json").is_file())
        p3.verify_batch(batch, runs / "registry", summary["integrity_sha256"])

    def test_runtime_error_in_the_second_experiment_is_isolated(self):
        calls = {"n": 0}
        def patched(original):
            def wrapper(*args, **kwargs):
                calls["n"] += 1
                if calls["n"] == 2:
                    raise RuntimeError("injected boom")
                return original(*args, **kwargs)
            return wrapper
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            summary, runs = self._run(folder, "run_experiment", patched)
            ids = [e["id"] for e in summary["experiments"]]
            failing = ids[1]
            self.assertEqual(failing, "biweekly-top2")
            self._assert_isolated(summary, runs, failing, "RUNTIME_ERROR:RuntimeError")

    def test_metrics_failure_is_isolated_and_publishes_no_ledger(self):
        calls = {"n": 0}
        def patched(original):
            def wrapper(*args, **kwargs):
                calls["n"] += 1
                if calls["n"] == 2:
                    raise ZeroDivisionError("injected metrics failure")
                return original(*args, **kwargs)
            return wrapper
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            summary, runs = self._run(folder, "metrics", patched)
            ids = [e["id"] for e in summary["experiments"]]
            failing = ids[1]
            self.assertEqual(failing, "biweekly-top2")
            self._assert_isolated(summary, runs, failing, "RUNTIME_ERROR:ZeroDivisionError")


class ComputationIoVsWriteIoTests(unittest.TestCase):
    def test_computation_oserror_is_a_runtime_error_for_that_experiment(self):
        calls = {"n": 0}
        original = p3.run_experiment
        def wrapper(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("injected computed-data read failure")
            return original(*args, **kwargs)
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            manifest = copy_fixture(folder)
            p3.run_experiment = wrapper
            try:
                summary = p3.run_batch(write_manifest(folder, manifest), folder / "runs")
            finally:
                p3.run_experiment = original
            failed = {e["id"]: e for e in summary["experiments"] if e["status"] == "FAILED"}
            batch = folder / "runs" / summary["batch_id"]
            self.assertEqual(failed["biweekly-top2"]["error"]["code"], "RUNTIME_ERROR:OSError")
            self.assertFalse((batch / "experiments" / "biweekly-top2" / "ledger.json").exists())
            self.assertEqual(summary["experiments"][0]["status"], "SUCCEEDED")
            p3.verify_batch(batch, folder / "runs" / "registry", summary["integrity_sha256"])

    def test_a_real_write_failure_is_not_disguised_as_a_failed_experiment(self):
        original = p3.exclusive_write
        def broken(path, blob):
            if Path(path).name == "ledger.json" and "experiments" in str(path):
                raise OSError("injected disk failure")
            return original(path, blob)
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            manifest = copy_fixture(folder)
            p3.exclusive_write = broken
            try:
                with self.assertRaises(OSError):
                    p3.run_batch(write_manifest(folder, manifest), folder / "runs")
            finally:
                p3.exclusive_write = original
            registry = folder / "runs" / "registry"
            entries = list(registry.glob("*.json")) if registry.exists() else []
            self.assertEqual(entries, [])          # nothing registered as complete


class ContentionTests(unittest.TestCase):
    def test_real_processes_race_for_one_batch_id(self):
        child = (
            "import sys\n"
            "sys.path.insert(0, r'" + str(HERE) + "')\n"
            "import phase3_pipeline as p3\n"
            "from pathlib import Path\n"
            "try:\n"
            "    p3.reserve_batch(Path(r'ROOT'), 'p3-race')\n"
            "    print('won')\n"
            "except Exception as exc:\n"
            "    print('lost:' + type(exc).__name__)\n")
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            code = child.replace("ROOT", str(folder))
            processes = [subprocess.Popen([sys.executable, "-B", "-c", code],
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                          text=True) for _ in range(4)]
            outputs = [proc.communicate()[0].strip() for proc in processes]
            created = (folder / "p3-race").is_dir()
        self.assertEqual(sum(1 for line in outputs if line == "won"), 1, outputs)
        self.assertTrue(all(line.startswith(("won", "lost:")) for line in outputs), outputs)
        self.assertTrue(created)

    def test_interrupted_process_registers_nothing_and_new_id_works(self):
        code = (
            "import sys, os\n"
            "sys.path.insert(0, r'" + str(HERE) + "')\n"
            "import phase3_pipeline as p3\n"
            "from pathlib import Path\n"
            "root = Path(r'ROOT')\n"
            "batch = p3.reserve_batch(root, 'p3-crash')\n"
            "p3.exclusive_write(batch / 'manifest.json', b'{}')\n"
            "os._exit(7)\n")
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            out = subprocess.run([sys.executable, "-B", "-c", code.replace("ROOT", str(folder))])
            self.assertEqual(out.returncode, 7)
            self.assertFalse((folder / "registry" / "p3-crash.json").exists())
            p3.reserve_batch(folder, "p3-crash-rerun")
            self.assertTrue((folder / "p3-crash-rerun").is_dir())


class DeviationTests(unittest.TestCase):
    def test_deviation_is_measured_against_the_frozen_budget(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            manifest = copy_fixture(folder)
            path = write_manifest(folder, manifest)
            summary = p3.run_batch(path, folder / "runs")
        exp = next(e for e in summary["experiments"] if e["status"] == "SUCCEEDED")
        dev = exp["deviation"]
        budget = D(dev["budget_reference_yuan"])
        self.assertEqual(budget, D("10000"))
        if dev["max_abs_close_budget_gap_yuan"] is not None:
            self.assertLessEqual(D(dev["max_abs_close_budget_gap_yuan"]),
                                 D("10000"))   # one position's worth at most
        self.assertGreaterEqual(dev["close_above_budget_sessions"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
