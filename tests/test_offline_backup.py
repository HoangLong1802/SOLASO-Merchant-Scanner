import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from scripts.maintenance import offline_backup as backup

class BackupTest(unittest.TestCase):
    def test_offline(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            src = backup.ProjectPaths(base/'src')
            dst = backup.ProjectPaths(base/'dst')
            dest = base/'backup'
            for rel in ('data/merchants.db','enrichment.sqlite3-wal','merchant_grid_test/checkpoint.json',
                        'exports/a.xlsx','data/recovery/jobs.json'):
                path = src.inside(rel)
                path.parent.mkdir(parents=True,exist_ok=True)
                path.write_bytes(b'fixture')
            with patch('scripts.maintenance.cutover.runtime',return_value=([1],None)):
                with self.assertRaises(RuntimeError):
                    backup.snapshot(src,dest)
                self.assertFalse(dest.exists())
            with patch('scripts.maintenance.cutover.runtime',return_value=([],None)), patch('psutil.net_connections',return_value=[]):
                backup.snapshot(src,dest)
                backup.restore(dst,dest)
                self.assertEqual(dst.inside('data/merchants.db').read_bytes(),b'fixture')
                with self.assertRaises(ValueError):
                    backup.restore(dst,dest)
                (dest/'payload/data/merchants.db').write_bytes(b'corrupt')
                with self.assertRaises(ValueError):
                    backup.restore(backup.ProjectPaths(base/'new'),dest)
