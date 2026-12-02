"""Download progress reads as a bar, and hub log lines stay inside the chat."""

from __future__ import annotations

import io
import logging
import sys
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from utils.download.hf import (
    capture_hub_download_logs,
    format_download_bar_line,
    format_download_progress,
    normalize_hub_phase,
)

GIB = 2**30


class ProgressTextTests(unittest.TestCase):
    def test_waiting_phases_read_downloading_once_bytes_arrive(self) -> None:
        for phase in (
            "on-disk download",
            "Downloading (incomplete total...)",
            "Hub size known",
        ):
            self.assertEqual(normalize_hub_phase(phase, 5), "downloading")
        self.assertIn(
            "waiting for first bytes",
            normalize_hub_phase("Downloading (incomplete total...)"),
        )
        self.assertEqual(
            normalize_hub_phase("Fetching 12 files", 5), "Fetching 12 files"
        )
        self.assertTrue(
            format_download_progress(GIB, 22 * GIB, "on-disk download").startswith(
                "downloading\n"
            )
        )

    def test_bar_width_and_numbers(self) -> None:
        line = format_download_bar_line(
            11 * GIB, 22 * GIB, bytes_per_s=20 * 2**20, bar_width=40
        )
        self.assertTrue(line.startswith("[" + "█" * 20 + "░" * 20 + "] 50"))
        self.assertIn("11.00 GiB / 22.00 GiB", line)
        self.assertIn("20.00 MiB/s", line)
        self.assertIn("ETA", line)


class HubLogCaptureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.terminal = io.StringIO()
        self.library_handler = logging.StreamHandler(self.terminal)
        self.hub = logging.getLogger("huggingface_hub")
        self.hub.addHandler(self.library_handler)
        self.addCleanup(self.hub.removeHandler, self.library_handler)

    def test_warnings_reach_the_chat_once_and_never_the_terminal(self) -> None:
        lines: list[str] = []
        with capture_hub_download_logs(lines.append):
            warn = logging.getLogger("huggingface_hub.utils._http").warning
            warn("Warning: You are sending unauthenticated requests to the HF Hub.")
            warn("Warning: You are sending unauthenticated requests to the HF Hub.")
            logging.getLogger("huggingface_hub.utils._fixes").info(
                "Still waiting to acquire lock on /x/.gitignore.lock (elapsed: 10.0 seconds)"
            )
        self.assertEqual(
            lines,
            ["hub warning: You are sending unauthenticated requests to the HF Hub."],
        )
        self.assertEqual(self.terminal.getvalue(), "")
        self.assertIn(self.library_handler, self.hub.handlers)

    def test_hub_problems_are_never_throttled_or_printed_twice(self) -> None:
        root_stream = io.StringIO()
        root_handler = logging.StreamHandler(
            root_stream
        )  # what configure_hub_verbose adds
        logging.getLogger().addHandler(root_handler)
        self.addCleanup(logging.getLogger().removeHandler, root_handler)
        lines: list[str] = []
        with capture_hub_download_logs(lines.append, min_interval_s=60):
            hub = logging.getLogger("huggingface_hub._snapshot_download")
            hub.info("Fetching 12 files")
            hub.warning(
                "Returning existing local_dir as remote repo cannot be accessed in `snapshot_download`"
            )
            hub.error("snapshot failed")
        self.assertEqual(
            lines,
            [
                "hub: Fetching 12 files",
                (
                    "hub warning: Returning existing local_dir as remote repo cannot be accessed "
                    "in `snapshot_download`"
                ),
                "hub error: snapshot failed",
            ],
        )
        self.assertEqual(root_stream.getvalue(), "")
        self.assertTrue(logging.getLogger("huggingface_hub").propagate)

    def test_library_handler_is_back_after_an_error(self) -> None:
        with (
            self.assertRaises(RuntimeError),
            capture_hub_download_logs(lambda _line: None),
        ):
            self.assertNotIn(self.library_handler, self.hub.handlers)
            raise RuntimeError("download failed")
        self.assertIn(self.library_handler, self.hub.handlers)


class RedirectLoggingTests(unittest.TestCase):
    def test_terminal_handlers_move_to_the_sink(self) -> None:
        from cli.tui.io import redirect_logging_streams, restore_logging_streams

        to_terminal = logging.StreamHandler(sys.__stderr__)
        elsewhere_stream = io.StringIO()
        elsewhere = logging.StreamHandler(elsewhere_stream)
        logger = logging.getLogger("sophon.test.redirect")
        for handler in (to_terminal, elsewhere):
            logger.addHandler(handler)
            self.addCleanup(logger.removeHandler, handler)
        sink = io.StringIO()
        isolated = {"sophon.test.redirect": logger}
        with (
            mock.patch.object(logging.Logger.manager, "loggerDict", isolated),
            mock.patch.object(logging.getLogger(), "handlers", []),
        ):
            moved = redirect_logging_streams(sink)
        self.assertEqual(moved, [(to_terminal, sys.__stderr__)])
        self.assertIs(to_terminal.stream, sink)
        self.assertIs(elsewhere.stream, elsewhere_stream)
        restore_logging_streams(moved)
        self.assertIs(to_terminal.stream, sys.__stderr__)


if __name__ == "__main__":
    unittest.main()
