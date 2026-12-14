"""Guards test isolation (named test_zz_ so unittest discovery runs it last).

HOW IT WORKS: the snapshot is taken when this module is IMPORTED - discovery imports every test module before running any test - and compared
after all other tests ran. It fails if any test left a patched `urllib.request.urlopen`, changed os.environ, or leaked a harness/MCP subprocess.
Root cause of the earlier combined-run errors: a fake urlopen installed by a model-client test was never removed and then hijacked the HTTP calls of
unrelated tests (the API test client and the emulated evaluator's MCP http executor).
"""
import os
import unittest
import urllib.request

ENV_AT_COLLECTION = dict(os.environ)
URLOPEN_AT_COLLECTION = urllib.request.urlopen


class IsolationTests(unittest.TestCase):
    def test_urlopen_is_the_original(self):
        self.assertIs(urllib.request.urlopen, URLOPEN_AT_COLLECTION, "a test left a patched urllib.request.urlopen installed")

    def test_environment_fully_restored(self):
        now = dict(os.environ)
        added = {k: now[k] for k in now.keys() - ENV_AT_COLLECTION.keys()}
        removed = sorted(ENV_AT_COLLECTION.keys() - now.keys())
        changed = sorted(k for k in now.keys() & ENV_AT_COLLECTION.keys() if now[k] != ENV_AT_COLLECTION[k])
        self.assertEqual((sorted(added), removed, changed), ([], [], []), "a test changed os.environ without restoring it")

    def test_no_leaked_child_processes(self):
        """Children of this test process that are still alive (zombies and our own helpers excluded) - read from /proc, no subprocess."""
        leaked = []
        for pid in filter(str.isdigit, os.listdir("/proc")):
            try:
                with open(f"/proc/{pid}/stat") as f:
                    stat = f.read()
                state, ppid = stat.rsplit(")", 1)[1].split()[:2]
                if int(ppid) == os.getpid() and state != "Z":
                    with open(f"/proc/{pid}/cmdline", "rb") as f:
                        leaked.append(f"{pid}: {f.read().replace(bytes(1), b' ').decode(errors='replace')[:100]}")
            except (OSError, ValueError, IndexError):
                continue
        self.assertEqual(leaked, [], f"leaked child processes: {leaked}")


if __name__ == "__main__":
    unittest.main()
