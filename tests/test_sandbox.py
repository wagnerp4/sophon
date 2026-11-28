from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from integrations.shell import landlock

_HAS_LANDLOCK = landlock.abi_version() >= 1


def _in_child(body) -> int:
    """Run body in a forked child, because a Landlock ruleset cannot be lifted again."""
    pid = os.fork()
    if pid == 0:
        try:
            os._exit(int(body()))
        except BaseException:  # noqa: BLE001 - a forked child must exit here, never unwind into the test runner
            os._exit(70)
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])


def _can_write(path: Path) -> bool:
    try:
        path.write_text("x", encoding="utf-8")
    except OSError:
        return False
    return True


class HandledRightsTests(unittest.TestCase):
    def test_handled_set_grows_with_the_abi(self) -> None:
        self.assertFalse(landlock.handled_fs(1) & (landlock.REFER | landlock.TRUNCATE))
        self.assertTrue(landlock.handled_fs(2) & landlock.REFER)
        self.assertTrue(landlock.handled_fs(3) & landlock.TRUNCATE)
        self.assertTrue(landlock.handled_fs(1) & landlock.WRITE_FILE)


@unittest.skipUnless(_HAS_LANDLOCK, "needs a kernel with Landlock")
class RestrictTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        self.inside = tmp / "inside"
        self.outside = tmp / "outside"
        self.inside.mkdir()
        self.outside.mkdir()
        self.victim = self.outside / "victim.txt"
        self.victim.write_text("original\n", encoding="utf-8")

    def test_read_rule_alone_denies_every_write(self) -> None:
        def body() -> int:
            landlock.restrict([("/", landlock.READ)])
            readable = self.victim.read_text(encoding="utf-8") == "original\n"
            return 0 if readable and not _can_write(self.inside / "a.txt") else 1

        self.assertEqual(_in_child(body), 0)

    def test_write_rule_stops_at_its_directory(self) -> None:
        def body() -> int:
            landlock.restrict(
                [
                    ("/", landlock.READ),
                    (str(self.inside), landlock.READ | landlock.WRITE),
                ]
            )
            escaped = _can_write(self.outside / "b.txt")
            try:
                os.truncate(self.victim, 0)
                escaped = True
            except OSError:
                pass
            return 0 if _can_write(self.inside / "a.txt") and not escaped else 1

        self.assertEqual(_in_child(body), 0)
        self.assertEqual(self.victim.read_text(encoding="utf-8"), "original\n")

    def test_file_rule_grants_only_that_file(self) -> None:
        def body() -> int:
            landlock.restrict(
                [
                    ("/", landlock.READ),
                    (str(self.victim), landlock.READ | landlock.WRITE),
                ]
            )
            return (
                0
                if _can_write(self.victim)
                and not _can_write(self.outside / "other.txt")
                else 1
            )

        self.assertEqual(_in_child(body), 0)


if __name__ == "__main__":
    unittest.main()
