import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import psutil
import app
from grid_scan import GridQueue, make_grid


class GosomRecoveryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.run_dir = Path(folder.name).resolve() / "merchant_grid_fixture"
        self.run_dir.mkdir()
        self.queue = GridQueue(self.run_dir)
        self.queue.initialize(make_grid((10.0, 106.0, 10.03, 106.03), 500))
        self.first = self.queue.next_pending()
        self.first.update(status="running", attempt=1)
        self.queue.save(self.first)
        self.second = self.queue.next_pending()
        self.second.update(status="running", attempt=2)
        self.queue.save(self.second)
        self.finished = self.queue.next_pending()
        self.finished.update(status="done", attempt=1, raw_count=8)
        self.queue.save(self.finished)

    def worker(self, cell, pid, created, *, executable=None, directory=None):
        root = directory or self.run_dir
        exe = executable or app.SCANNER.resolve()
        out = root / (cell["id"] + ("" if cell["attempt"] == 1 else f".attempt{cell['attempt']}") + ".csv")
        argv = [str(exe), "-input", str(root / "queries.txt"), "-results", str(out)]
        process = Mock(pid=pid)
        process.create_time.return_value = created
        process.exe.return_value = str(exe)
        process.cmdline.return_value = argv
        command = self.run_dir / f"{cell['id']}.command.json"
        command.write_text(json.dumps({"attempt": cell["attempt"], "argv": argv}), encoding="utf-8")
        os.utime(command, (created, created))
        return process

    def test_windows_restart_retries_interrupted_cells_and_keeps_completed(self):
        saved = {"process_identity": {"pid": 22712, "create_time": 100.0,
                                      "executable": str(app.SCANNER.resolve())}}
        with patch.object(app, "_gosom_processes", return_value=[]):
            workers = app._gosom_workers(self.run_dir, self.queue, saved)
        self.queue.retry_incomplete(exclude=tuple(workers))
        self.assertEqual(self.queue.get(self.first["id"])["status"], "pending")
        done = self.queue.get(self.finished["id"])
        self.assertEqual((done["status"], done["raw_count"]), ("done", 8))

    def test_reused_pid_with_different_creation_time_is_never_adopted(self):
        worker = self.worker(self.first, 22712, 200.0)
        saved = {"process_identity": {"pid": 22712, "create_time": 100.0,
                                      "executable": str(app.SCANNER.resolve())}}
        with patch.object(app, "_gosom_processes", return_value=[worker]):
            self.assertEqual(app._gosom_workers(self.run_dir, self.queue, saved), {})
        worker.kill.assert_not_called()
        worker.terminate.assert_not_called()

    def test_unrelated_binary_same_name_or_other_scan_is_not_adopted(self):
        other_exe = self.run_dir / "other" / app.SCANNER.name
        unrelated = self.worker(self.first, 22712, 100, executable=other_exe)
        unrelated.info = {"name": app.SCANNER.name, "exe": str(other_exe)}
        with patch.object(app.psutil, "process_iter", return_value=[unrelated]):
            self.assertIsNone(app._running_gosom_pid())
        other_session = self.worker(self.second, 100, 100, directory=self.run_dir.parent)
        with patch.object(app, "_gosom_processes", return_value=[unrelated, other_session]):
            self.assertEqual(app._gosom_workers(self.run_dir, self.queue, {}), {})
        unrelated.kill.assert_not_called()
        other_session.kill.assert_not_called()

    def test_recovery_preserves_multiple_owned_workers_and_skips_finished_cell(self):
        first = self.worker(self.first, 200, 100)
        second = self.worker(self.second, 201, 101)
        first.wait.side_effect = psutil.TimeoutExpired(0)
        stale = self.worker(self.finished, 202, 102)
        with patch.object(app, "_gosom_processes", return_value=[first, second, stale]):
            workers = app._gosom_workers(self.run_dir, self.queue, {})
        self.assertEqual(set(workers), {self.first["id"], self.second["id"]})
        self.queue.retry_incomplete(exclude=tuple(workers))
        self.assertEqual(self.queue.get(self.second["id"])["status"], "running")
        scan = dict(queue=self.queue, recovery_workers=workers)
        self.assertTrue(app._attach_next_gosom(scan))
        self.assertEqual(scan["process"].pid, first.pid)
        self.assertIsNone(scan["process"].poll())
        first.kill.assert_not_called()
        self.assertTrue(app._attach_next_gosom(scan))
        self.assertEqual(scan["process"].pid, second.pid)
        self.assertFalse(app._attach_next_gosom(scan))
