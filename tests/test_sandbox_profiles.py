from __future__ import annotations

import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from harness.sandbox_profile import (
    BUILTINS,
    ProfileError,
    parse_profile,
    parse_profiles,
)


class ProfileTests(unittest.TestCase):
    def test_builtins_keep_the_old_mode_names(self) -> None:
        self.assertEqual(
            {name: p.mode for name, p in BUILTINS.items()},
            {name: name for name in BUILTINS},
        )
        ranks = [
            BUILTINS[name].rank
            for name in ("full", "workspace-write", "read-only", "vm")
        ]
        self.assertEqual(ranks, sorted(ranks))

    def test_parse_maps_backend_and_workspace_to_a_mode(self) -> None:
        self.assertEqual(parse_profile("Reader", {}).mode, "read-only")
        writer = parse_profile("writer", {"backend": "bwrap", "workspace": "rw"})
        self.assertEqual(
            (writer.name, writer.backend, writer.mode),
            ("writer", "bwrap", "workspace-write"),
        )
        self.assertEqual(parse_profile("box", {"backend": "vm"}).mode, "vm")

    def test_invalid_profiles_are_rejected_with_a_reason(self) -> None:
        bad = {
            "read-only": {},
            "x": {"backend": "docker"},
            "y": {"workspace": "none"},
            "z": {"backend": "vm", "workspace": "rw"},
            "w": {"net": "engine"},
            "v": ["not", "a", "mapping"],
        }
        for name, data in bad.items():
            with self.assertRaises(ProfileError, msg=name):
                parse_profile(name, data)

    def test_parse_profiles_keeps_errors_instead_of_dropping_them(self) -> None:
        profiles, errors = parse_profiles(
            {"scratch": {"backend": "vm"}, "broken": {"backend": "docker"}}
        )
        self.assertIn("scratch", profiles)
        self.assertIn("full", profiles)
        self.assertNotIn("broken", profiles)
        self.assertIn("backend must be one of", errors["broken"])


if __name__ == "__main__":
    unittest.main()
