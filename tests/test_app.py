import tempfile
import threading
import unittest
import weakref
from pathlib import Path
from unittest import mock

import fixtures  # noqa: F401  (puts the repo on sys.path)

try:
    from nizam import app
except ImportError:
    app = None   # no pyobjc: Windows, or a Python outside Nizam's venv


class Snap(dict):
    """A dict that can be weakly referenced."""


@unittest.skipIf(app is None, "needs pyobjc")
class BuildLoopTest(unittest.TestCase):
    def test_old_boards_are_freed_while_the_loop_runs(self):
        flag = Path(tempfile.mkdtemp()) / "quit"
        refs, alive = [], []

        class Board:
            def snapshot(self):
                # Counted from inside the loop: the thread ending would free them all anyway.
                alive.append(sum(r() is not None for r in refs))
                if len(refs) == 20:
                    flag.touch()
                snap = Snap()
                refs.append(weakref.ref(snap))
                return snap

        delegate = app.AppDelegate.alloc().init()
        delegate.board = Board()
        with mock.patch.object(app, "QUIT_FLAG", flag), mock.patch.object(app, "REFRESH_SECS", 0), \
             mock.patch.object(app.peers, "merge", lambda s: s), \
             mock.patch.object(app.providers, "active", lambda: []):
            t = threading.Thread(target=delegate._build_loop, daemon=True)
            t.start()
            t.join(10)
        self.assertFalse(t.is_alive())
        self.assertEqual(len(alive), 21)
        self.assertLessEqual(max(alive), 2)


if __name__ == "__main__":
    unittest.main()
