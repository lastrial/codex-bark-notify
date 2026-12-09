"""Device Token configuration tests. Only temporary files and fake Tokens are used."""
import fcntl
import getpass
import json
import os
from pathlib import Path
import pty
import select
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import uuid

sys.dont_write_bytecode = True
SKILL = Path(__file__).resolve().parents[1] / "skills" / "bark-task-notify"
sys.path.insert(0, str(SKILL / "scripts"))
import manage
import notify
import question
import read_thread_title

OLD = b"FAKE_BARK_TOKEN_OLD"
NEW = b"FAKE_BARK_TOKEN_NEW"


class TokenConfigurationTests(unittest.TestCase):
    def setUp(self):
        # Run from a scratch directory, never from a live notification runtime.
        self.temporary = tempfile.TemporaryDirectory(prefix="bark-token-test-", dir=Path.cwd().resolve())
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.config = str(self.root / "config.toml")
        self.runtime = str(self.root / "runtime")
        self.key = self.root / "secrets" / "device-token"
        self.codex = shutil.which("true")
        Path(self.config).write_text('notify = ' + json.dumps([self.codex]) + '\n# keep me\n')

    def write_key(self, data=OLD):
        self.key.parent.mkdir(mode=0o700, exist_ok=True)
        self.key.write_bytes(data)
        self.key.chmod(0o600)

    def install(self):
        self.write_key()
        manage.manage("enable", self.config, self.runtime, codex=self.codex, key_file=str(self.key))

    def configure(self, key_file=None):
        with mock.patch.object(manage, "prompt_token", return_value=NEW):
            return manage.manage("configure-token", self.config, self.runtime, key_file=key_file)

    def assert_error(self, code, function, *args, **kwargs):
        with self.assertRaisesRegex(manage.InstallError, "^" + code + "$"):
            function(*args, **kwargs)

    def test_first_configuration_then_enable(self):
        result = self.configure(str(self.key))
        self.assertEqual(result["result"], "token_configured")
        self.assertEqual(self.key.read_bytes(), NEW)
        self.assertEqual(stat.S_IMODE(self.key.stat().st_mode), 0o600)
        self.assertFalse(Path(self.runtime).exists())
        manage.manage("enable", self.config, self.runtime, codex=self.codex, key_file=str(self.key))
        self.assertTrue(notify.active_runtime(self.runtime))

    def test_rotation_preserves_settings_callbacks_activation_and_state(self):
        self.install()
        paths = [Path(self.config)] + list(Path(self.runtime).glob("*"))
        before = {path: path.read_bytes() for path in paths if path.is_file()}
        # A replacement must not read the previous secret.
        original_read = os.read
        def read(fd, maximum):
            if os.fstat(fd).st_ino == self.key.stat().st_ino:
                self.fail("Read the old Token")
            return original_read(fd, maximum)
        with mock.patch.object(os, "read", side_effect=read):
            self.assertEqual(self.configure()["result"], "token_updated")
        self.assertEqual(self.key.read_bytes(), NEW)
        self.assertEqual(self.key.stat().st_nlink, 1)
        self.assertEqual(before, {path: path.read_bytes() for path in before})
        self.assertTrue(manage.code_intact(self.runtime, manage.installed(self.runtime, self.config)))

    def test_both_notification_workers_use_the_new_token(self):
        self.install()
        self.configure()
        manage.set_active(self.runtime, True, "questions-activation.json")
        seen = []
        def fake_send(path, payload, deadline):
            seen.append((notify.read_key(path), payload.get("sound", "calypso")))
            return {"state": "sent", "reason": "accepted"}
        metadata = {"source": "appServer", "threadSource": "user", "name": "Token test"}
        thread_id, turn_id = str(uuid.uuid4()), str(uuid.uuid4())
        with mock.patch.object(read_thread_title, "read_completion_metadata", return_value=metadata), \
                mock.patch.object(notify, "network_child", side_effect=fake_send):
            self.assertEqual(notify.worker(self.runtime, self.codex, thread_id, turn_id)["state"], "sent")
            self.assertEqual(question.worker(self.runtime, self.codex, thread_id, turn_id, "call_test")["state"], "sent")
        self.assertEqual(seen, [(NEW.decode(), "calypso"), (NEW.decode(), "alarm")])

    def test_invalid_mismatched_or_cancelled_input_preserves_old_token(self):
        self.install()
        cases = [("", None, "token_invalid"), ("https://api.day.app/fake", None, "token_invalid"),
                 ("a b", None, "token_invalid"), ("x\n", None, "token_invalid"),
                 ("x\x7f", None, "token_invalid"), ("x" * 513, None, "token_invalid"),
                 ("x\u0080", None, "token_invalid"), ("x\u200b", None, "token_invalid"),
                 (NEW.decode(), OLD.decode(), "token_mismatch"),
                 (KeyboardInterrupt(), None, "input_cancelled"), (EOFError(), None, "input_cancelled")]
        for first, second, error in cases:
            with self.subTest(error=error, first=first), \
                    mock.patch.object(sys.stdin, "isatty", return_value=True), \
                    mock.patch.object(getpass, "getpass", side_effect=[first, second]):
                self.assert_error(error, manage.configure_token, self.config, self.runtime)
                self.assertEqual(self.key.read_bytes(), OLD)

    def test_utf8_byte_limit_and_no_echo_fallback(self):
        with mock.patch.object(sys.stdin, "isatty", return_value=True):
            value = "é" * 256
            with mock.patch.object(getpass, "getpass", side_effect=[value, value]):
                self.assertEqual(len(manage.prompt_token()), 512)
            with mock.patch.object(getpass, "getpass", side_effect=[value + "é"]):
                self.assert_error("token_invalid", manage.prompt_token)
            def fallback(prompt):
                import warnings
                warnings.warn("Cannot control echo", getpass.GetPassWarning)
                self.fail("Echo fallback continued")
            with mock.patch.object(getpass, "getpass", side_effect=fallback):
                self.assert_error("interactive_terminal_required", manage.prompt_token)

    def test_uninstalled_requires_a_path_and_installed_rejects_path_switch(self):
        self.assert_error("key_file_required", self.configure)
        self.install()
        self.assert_error("key_file_conflict", self.configure, str(self.root / "other-token"))
        self.assertEqual(self.key.read_bytes(), OLD)

    def test_initial_configuration_does_not_create_a_conflicting_runtime(self):
        self.assert_error("key_file_in_runtime", self.configure, str(Path(self.runtime) / "device-token"))
        self.assertFalse(Path(self.runtime).exists())

    def test_unsafe_files_and_symlink_ancestors_are_rejected(self):
        self.write_key()
        for kind in ("permissions", "symlink", "hardlink", "ancestor"):
            with self.subTest(kind=kind):
                other = self.root / (kind + "-token")
                if kind == "permissions":
                    other.write_bytes(OLD)
                    other.chmod(0o644)
                elif kind == "symlink":
                    other.symlink_to(self.key)
                elif kind == "hardlink":
                    os.link(self.key, other)
                else:
                    other.symlink_to(self.key.parent, target_is_directory=True)
                    other = other / self.key.name
                self.assert_error("unsafe_path" if kind in ("symlink", "ancestor") else "unsafe_key_file",
                                  self.configure, str(other))
                if kind == "hardlink":
                    other.unlink()
        self.assertEqual(self.key.read_bytes(), OLD)

    def test_concurrent_token_or_configuration_change_is_not_overwritten(self):
        self.install()
        def changed_token():
            self.key.write_bytes(b"FAKE_CONCURRENT_TOKEN")
            return NEW
        with mock.patch.object(manage, "prompt_token", side_effect=changed_token):
            self.assert_error("token_changed", manage.configure_token, self.config, self.runtime)
        self.assertEqual(self.key.read_bytes(), b"FAKE_CONCURRENT_TOKEN")
        def changed_settings():
            path = Path(self.runtime) / "config.json"
            value = json.loads(path.read_bytes())
            value["key_file"] = str(self.root / "different-token")
            manage.set_private_json(str(path), value)
            return NEW
        with mock.patch.object(manage, "prompt_token", side_effect=changed_settings):
            self.assert_error("config_changed", manage.configure_token, self.config, self.runtime)
        self.assertEqual(self.key.read_bytes(), b"FAKE_CONCURRENT_TOKEN")
        self.assertEqual(list(self.key.parent.glob(".bark-device-token-*")), [])

    def test_active_delivery_blocks_rotation_and_write_failure_preserves_old_token(self):
        self.install()
        gate = os.open(str(Path(self.runtime) / "delivery.lock"), os.O_RDWR)
        try:
            fcntl.flock(gate, fcntl.LOCK_SH | fcntl.LOCK_NB)
            with mock.patch.object(manage, "LOCK_BUDGET", 0.06):
                self.assert_error("lock_timeout", self.configure)
        finally:
            os.close(gate)
        self.assertEqual(self.key.read_bytes(), OLD)
        with mock.patch.object(os, "replace", side_effect=OSError("simulated disk failure")):
            with self.assertRaises(OSError):
                self.configure()
        self.assertEqual(self.key.read_bytes(), OLD)
        self.assertEqual(list(self.key.parent.glob(".bark-device-token-*")), [])

    def cli(self, *extra):
        return [sys.executable, "-B", str(SKILL / "scripts" / "manage.py"), "configure-token",
                "--config", self.config, "--runtime", self.runtime, *extra]

    def test_post_replace_sync_failure_reports_that_the_token_may_have_changed(self):
        self.install()
        with mock.patch.object(os, "fsync", side_effect=[None, OSError("simulated sync failure")]):
            self.assert_error("token_save_uncertain", self.configure)
        self.assertEqual(self.key.read_bytes(), NEW)
        self.assertEqual(list(self.key.parent.glob(".bark-device-token-*")), [])

    def test_cli_rejects_piped_input_without_saving_or_echoing(self):
        result = subprocess.run(self.cli("--key-file", str(self.key)), input=NEW + b"\n",
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"interactive_terminal_required", result.stderr)
        self.assertNotIn(NEW, result.stdout + result.stderr)
        self.assertFalse(self.key.exists())

    def tty_configure(self, cancel=False):
        master, slave = pty.openpty()
        process = subprocess.Popen(self.cli("--key-file", str(self.key)), stdin=slave, stdout=slave,
                                   stderr=slave, start_new_session=True)
        output = bytearray()
        def read_until(expected):
            deadline = time.monotonic() + 5
            while expected not in output:
                if time.monotonic() >= deadline:
                    self.fail("Timed out waiting for terminal prompt: " + repr(bytes(output)))
                if select.select([master], [], [], 0.1)[0]:
                    output.extend(os.read(master, 4096))
        try:
            read_until("Bark Device Token（输入隐藏）: ".encode())
            os.write(master, NEW + b"\n")
            read_until("再次输入 Device Token: ".encode())
            if cancel:
                process.send_signal(signal.SIGINT)
                expected = b"input_cancelled"
            else:
                os.write(master, NEW + b"\n")
                expected = b"token_updated"
            read_until(expected)
            self.assertEqual(process.wait(timeout=5), 1 if cancel else 0)
            self.assertNotIn(NEW, output)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
            os.close(master)
            os.close(slave)

    def test_real_tty_hides_input_and_updates_the_token(self):
        self.install()
        self.tty_configure()
        self.assertEqual(self.key.read_bytes(), NEW)

    def test_real_tty_cancellation_preserves_the_token(self):
        self.install()
        self.tty_configure(cancel=True)
        self.assertEqual(self.key.read_bytes(), OLD)


if __name__ == "__main__":
    unittest.main()
