import tempfile
import unittest
from unittest.mock import Mock, patch

import pair


class PairCompletionTest(unittest.TestCase):
    @patch("pair.shutil.which", return_value="cli")
    @patch("pair.threading.Thread")
    @patch("pair.usage.collect", return_value={"claude": {"left": 0}, "codex": {"left": 1}})
    def test_owner_message_after_stop(self, collect, thread, which):
        with tempfile.TemporaryDirectory() as root:
            harness = Mock()
            harness.state_dir.return_value = root
            session = pair.Pair(root, "test", harness, minutes=0)
            session.launch = Mock()
            session.wrap_up = lambda db, reason: reason
            session.inbox.put(("owner", "Please check again"))

            def finish(db, last_id):
                self.assertFalse(session.done(db, "claude"))
                db.execute("UPDATE messages SET seen = 1 WHERE recipient = 'codex'")
                db.execute("UPDATE agents SET done = 1 WHERE name = 'codex'")
                return last_id

            session.show = finish
            state = Mock()
            state.execute.return_value = []
            self.assertEqual(session.run(state), "codex marked done.")
            session.launch.assert_called_once()
