"""Check Windows-specific paths and lock ownership on every test platform."""

from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import Mock, patch


SCRIPTS = Path(__file__).resolve().parents[1] / "skills/personal-mentor/scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    import portable
    import session


class PortabilityTest(unittest.TestCase):
    def test_mutex_ownership_and_handle_cleanup(self):
        with patch("ctypes.WinDLL", create=True) as loader:
            api = loader.return_value
            api.CreateMutexW.return_value = 123
            api.WaitForSingleObject.return_value = 0x102  # WAIT_TIMEOUT
            with self.assertRaises(BlockingIOError):
                with portable._windows_mutex(SCRIPTS, blocking=False):
                    self.fail("The mutex was not acquired")
            api.WaitForSingleObject.assert_called_once_with(123, 0)
            api.ReleaseMutex.assert_not_called()
            api.CloseHandle.assert_called_once_with(123)

            api.reset_mock()
            api.WaitForSingleObject.return_value = 0x80  # WAIT_ABANDONED
            with self.assertRaisesRegex(ValueError, "Interrupted"):
                with portable._windows_mutex(SCRIPTS, blocking=True):
                    raise ValueError("Interrupted write")
            api.ReleaseMutex.assert_called_once_with(123)
            api.CloseHandle.assert_called_once_with(123)

    def test_junction_and_cloud_file_are_distinct(self):
        path = Mock()
        path.lstat.return_value = SimpleNamespace(st_mode=0, st_reparse_tag=0xa0000003)
        self.assertTrue(portable.is_link(path))
        path.lstat.return_value = SimpleNamespace(st_mode=0, st_reparse_tag=0x9000001a)
        self.assertFalse(portable.is_link(path))

    def test_generated_windows_command_quotes_paths_for_both_shells(self):
        exe = r"C:\Program Files\Python\python.exe"
        script = r"C:\学习\session.py"
        command = session.windows_hook(exe, script, r"C:\O'Brien & $HOME %TEMP%")
        self.assertIn("O''Brien", command)
        self.assertIn(exe, command)
        self.assertIn(script, command)
        self.assertNotIn("$HOME", command)
        self.assertNotIn("%TEMP%", command)
        self.assertNotIn("PERSONAL_MENTOR_HOME", session.windows_hook(exe, script, None))
        with self.assertRaises(ValueError):
            session.windows_hook(exe, script, 'C:\\bad"path')
