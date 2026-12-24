import copy
import tempfile
import unittest
from pathlib import Path
from access_manager import PolicyStore, validate, encode
from access_dock import Row, Snapshot, click_valid, batch_valid, candidate, trigger_bounds, dock_bounds

ROOT = Path(__file__).resolve().parents[1]

class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.raw = (ROOT / "readonly-config.example.json").read_bytes()
        self.data = validate(self.raw)

    def test_empty_template(self):
        self.assertEqual(self.data["chats"], [])

    def test_reject_send(self):
        for field in ["send_enabled", "auto_popout", "read_opens_chat", "switch_main_chat", "start_tray", "hand_back_focus"]:
            with self.subTest(field=field):
                altered = copy.deepcopy(self.data)
                altered[field] = True
                with self.assertRaises(ValueError):
                    validate(encode(altered))

    def test_batch_save_and_restore(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "readonly-config.json"
            path.write_bytes(self.raw)
            store = PolicyStore(path)
            next_data = candidate(self.data, {"TEST_ONE": (True, False), "TEST_TWO": (True, True)})
            backup = store.save(next_data, self.raw)
            self.assertEqual(len(list(store.backups.glob("*.json"))), 1)
            self.assertEqual(len(store.load()[0]["chats"]), 2)
            with self.assertRaises(RuntimeError):
                store.save(self.data, self.raw)
            self.assertEqual(store.restore_candidate(backup, next_data)["chats"], [])

    def test_stale_and_duplicate(self):
        row = Row("TEST_ONE", False, (0, 0, 100, 50))
        view = (0, 0, 100, 300)
        snap = Snapshot(1, view, (row,), {"TEST_ONE": 1}, {"TEST_ONE": False})
        self.assertTrue(click_valid(snap, snap, row))
        stale = Snapshot(1, view, (Row("TEST_TWO", False, row.rect),), {"TEST_TWO": 1}, {"TEST_TWO": False})
        self.assertFalse(click_valid(snap, stale, row))
        dup = Snapshot(1, view, (row,), {"TEST_ONE": 2}, {"TEST_ONE": False})
        self.assertFalse(batch_valid({"TEST_ONE": (True, False)}, dup))

    def test_geometry(self):
        work = (0, 0, 1920, 1080)
        self.assertEqual(trigger_bounds((100, 100, 500, 700), work), (458, 68, 42, 28))
        self.assertIsNotNone(dock_bounds((100, 100, 400, 500), work, footer=54))

if __name__ == "__main__":
    unittest.main()
