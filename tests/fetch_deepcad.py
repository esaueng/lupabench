"""Tiny end-to-end fixtures; no dataset or network access."""
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import unittest


def archive_bytes(content=b'{}'):
    def tar(files, mode):
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode=mode) as archive:
            for name, data in files.items():
                member = tarfile.TarInfo(name)
                member.size = len(data)
                archive.addfile(member, io.BytesIO(data))
        return output.getvalue()
    inner = tar({"cad_json/0000/00000001.json": content}, "w:gz")
    return tar({"data/cad_json.tar.gz": inner,
                "data/train_val_test_split.json": b'{}'}, "w")


class FetchTests(unittest.TestCase):
    def setUp(self):
        # All outputs stay inside the owning package's build directory.
        Path("target").mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir="target", prefix="fetch-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.cache = self.root / "cache"
        self.tools = self.root / "bin"
        self.tools.mkdir()
        self.fixture = self.root / "fixture.tar"
        self.fixture.write_bytes(archive_bytes())
        self.digest = hashlib.sha256(self.fixture.read_bytes()).hexdigest()
        self.log = self.root / "calls"
        script = '''#!PYTHON
import json, os, pathlib, shutil, subprocess, sys
tool = pathlib.Path(sys.argv[0]).name
with open(os.environ["MOCK_LOG"], "a") as log:
    log.write(json.dumps([tool, sys.argv[1:]]) + "\\n")
if tool == "curl":
    data = pathlib.Path(os.environ["MOCK_FIXTURE"]).read_bytes()
    mode = os.environ.get("MOCK_MODE", "valid")
    if mode in ("tls-error", "downgrade"):
        sys.exit(60 if mode == "tls-error" else 1)
    if mode == "tampered":
        data = b"tampered"
    if mode == "partial":
        data = data[:16]
    if "-o" in sys.argv:
        pathlib.Path(sys.argv[sys.argv.index("-o") + 1]).write_bytes(data)
    else:
        sys.stdout.buffer.write(data)
    sys.exit(18 if mode == "partial" else 0)
sys.exit(subprocess.call([os.environ["REAL_TAR"], *sys.argv[1:]]))
'''.replace("PYTHON", shutil.which("python3"))
        for tool in ["curl", "tar"]:
            path = self.tools / tool
            path.write_text(script)
            path.chmod(0o700)
        self.env = dict(os.environ, PATH=str(self.tools) + os.pathsep + os.environ["PATH"],
                        MOCK_LOG=str(self.log), MOCK_FIXTURE=str(self.fixture),
                        REAL_TAR=shutil.which("tar"))
        self.env.pop("LUPABENCH_DEEPCAD_SHA256", None)

    def fetch(self, mode="valid", pin=None):
        env = dict(self.env, MOCK_MODE=mode)
        if pin is not None:
            env["LUPABENCH_DEEPCAD_SHA256"] = pin
        result = subprocess.run([os.environ["LUPABENCH_BIN"], "fetch", "deepcad",
                                 "--cache", str(self.cache)], env=env,
                                text=True, capture_output=True)
        return result

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def assert_no_tar(self):
        self.assertFalse(any(tool == "tar" for tool, _ in self.calls()))

    def test_valid_first_fetch_and_verified_offline_cache(self):
        result = self.fetch(pin=self.digest)
        self.assertEqual(result.returncode, 0, result.stderr)
        curl = next(args for tool, args in self.calls() if tool == "curl")
        self.assertEqual(curl[0], "--disable")
        for flag in ["--proto", "--proto-redir"]:
            self.assertEqual(curl[curl.index(flag) + 1], "=https")
        self.assertIn("https://www.cs.columbia.edu/cg/deepcad/data.tar", curl)
        data = self.cache / "deepcad/data/cad_json/0000/00000001.json"
        data.write_text("poisoned extracted cache")
        self.log.unlink()
        result = self.fetch(mode="tls-error", pin=self.digest)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(tool == "curl" for tool, _ in self.calls()))
        self.assertEqual(data.read_text(), "{}")

    def test_unpinned_https_fetch_remains_supported(self):
        result = self.fetch()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_tampered_download_pin_fails_before_extraction(self):
        self.assertNotEqual(self.fetch("tampered", self.digest).returncode, 0)
        self.assert_no_tar()
        self.assertFalse((self.cache / "deepcad/https-v1/data.tar").exists())

    def test_tampered_cache_fails_before_extraction(self):
        self.assertEqual(self.fetch().returncode, 0)
        (self.cache / "deepcad/https-v1/data.tar").write_bytes(b"poison")
        self.log.unlink()
        self.assertNotEqual(self.fetch().returncode, 0)
        self.assert_no_tar()

    def test_partial_transfer_is_removed_and_can_retry(self):
        self.assertNotEqual(self.fetch("partial").returncode, 0)
        self.assert_no_tar()
        self.assertFalse((self.cache / "deepcad/.fetch-in-progress").exists())
        self.assertFalse((self.cache / "deepcad/https-v1/data.tar").exists())
        self.assertEqual(self.fetch().returncode, 0)

    def test_missing_receipt_and_legacy_extraction_never_bypass_download(self):
        legacy = self.cache / "deepcad/data/cad_json"
        legacy.mkdir(parents=True)
        (self.cache / "deepcad/data.tar").write_bytes(b"legacy untrusted")
        self.assertEqual(self.fetch().returncode, 0)
        (self.cache / "deepcad/https-v1/data.sha256").unlink()
        self.log.unlink()
        self.assertNotEqual(self.fetch("tls-error").returncode, 0)
        self.assert_no_tar()
        self.assertTrue(any(tool == "curl" for tool, _ in self.calls()))

    def test_tls_error_and_downgrade_never_extract(self):
        for mode in ["tls-error", "downgrade"]:
            with self.subTest(mode=mode):
                self.assertNotEqual(self.fetch(mode).returncode, 0)
                self.assert_no_tar()

    def test_invalid_pin_fails_before_tools(self):
        for pin in ["", "a" * 63, "g" * 64, "a" * 64 + "\n"]:
            with self.subTest(pin=pin):
                self.assertNotEqual(self.fetch(pin=pin).returncode, 0)
                self.assertEqual(self.calls(), [])

    def test_missing_archive_with_receipt_fails_closed(self):
        self.assertEqual(self.fetch().returncode, 0)
        (self.cache / "deepcad/https-v1/data.tar").unlink()
        self.log.unlink()
        self.assertNotEqual(self.fetch().returncode, 0)
        self.assert_no_tar()

    def test_stale_partial_or_symlink_is_not_reused(self):
        partial = self.cache / "deepcad/.fetch-in-progress"
        partial.parent.mkdir(parents=True)
        sentinel = self.root / "sentinel"
        sentinel.mkdir()
        (sentinel / "data.tar").write_text("do not overwrite")
        partial.symlink_to(sentinel, target_is_directory=True)
        self.assertNotEqual(self.fetch().returncode, 0)
        self.assertEqual(self.calls(), [])
        self.assertEqual((sentinel / "data.tar").read_text(), "do not overwrite")

    def test_pin_detects_joint_archive_and_receipt_replacement(self):
        self.assertEqual(self.fetch(pin=self.digest).returncode, 0)
        replacement = archive_bytes(b'{"poisoned": true}')
        authenticated = self.cache / "deepcad/https-v1"
        (authenticated / "data.tar").write_bytes(replacement)
        (authenticated / "data.sha256").write_text(hashlib.sha256(replacement).hexdigest())
        self.log.unlink()
        self.assertNotEqual(self.fetch(pin=self.digest).returncode, 0)
        self.assert_no_tar()

    def test_malformed_receipt_fails_closed(self):
        self.assertEqual(self.fetch().returncode, 0)
        (self.cache / "deepcad/https-v1/data.sha256").write_text("untrusted")
        self.log.unlink()
        self.assertNotEqual(self.fetch().returncode, 0)
        self.assertEqual(self.calls(), [])

    def test_symlinked_cached_archive_is_rejected(self):
        self.assertEqual(self.fetch().returncode, 0)
        cached = self.cache / "deepcad/https-v1/data.tar"
        cached.unlink()
        cached.symlink_to(self.fixture)
        self.log.unlink()
        self.assertNotEqual(self.fetch().returncode, 0)
        self.assert_no_tar()


if __name__ == "__main__":
    unittest.main()
