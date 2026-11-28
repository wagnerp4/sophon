"""Landlock choices that hold on any host: rights by ABI, no syscall off Linux."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from integrations.shell import landlock as ll


class LandlockAbiTests(unittest.TestCase):
    def test_handled_rights_follow_the_abi(self) -> None:
        # A kernel rejects rights it does not know: REFER from ABI 2, TRUNCATE from 3.
        self.assertEqual(ll.handled_fs(1) & (ll.REFER | ll.TRUNCATE), 0)
        self.assertEqual(ll.handled_fs(2) & (ll.REFER | ll.TRUNCATE), ll.REFER)
        self.assertEqual(ll.handled_fs(3) & ll.WRITE, ll.WRITE)  # no rule, no write

    @unittest.skipIf(sys.platform.startswith("linux"), "probed for real on Linux")
    def test_other_systems_never_make_the_syscall(self) -> None:
        with mock.patch.object(ll, "_syscall") as syscall:
            self.assertEqual(ll.abi_version(), 0)
            with mock.patch.object(ll, "abi_version", return_value=0):
                self.assertRaises(OSError, ll.restrict, [])
        syscall.assert_not_called()
