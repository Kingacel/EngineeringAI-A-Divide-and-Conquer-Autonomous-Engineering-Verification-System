"""Guards against committing personal data or credentials (run in CI and before every submission).

HOW IT WORKS: scans every text file for key/token patterns, e-mail addresses, personal absolute paths (Windows user
folders, /home/<user>, Termux) and checks image files for embedded metadata. Placeholders such as REPLACE_WITH_...
and loopback addresses are allowed.
"""
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATTERNS = {
    "api key": re.compile(r"(sk-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|ghp_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})"),
    "private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY"),
    "bearer token": re.compile(r"Bearer [A-Za-z0-9._-]{24,}"),
    "assigned secret": re.compile(r"(?i)(api[_-]?key|secret|password|token)\s*[:=]\s*['\"][A-Za-z0-9/+_.-]{12,}['\"]"),
    "email": re.compile(r"\b[A-Za-z0-9._%+-]+@(?!example\.)[A-Za-z0-9.-]+\.[a-z]{2,}\b"),
    "windows user path": re.compile(r"[A-Za-z]:\\\\?(Users|code)\\\\"),
    "unix home path": re.compile(r"/(home|Users)/(?!claude\b|user\b|runner\b)[a-z0-9_-]+/"),
    "termux path": re.compile(r"/data/data/com\.termux"),
}
SKIP_DIRS = {".git", "__pycache__", "node_modules"}
SKIP_FILES = {"test_no_secrets.py"}


class SecretScan(unittest.TestCase):
    def test_no_secrets_or_personal_paths(self):
        hits = []
        for p in ROOT.rglob("*"):
            if not p.is_file() or SKIP_DIRS & set(p.parts) or p.name in SKIP_FILES or p.suffix.lower() in (".png", ".jpg", ".pdf", ".zip", ".dxf", ".step", ".stl"):
                continue
            try:
                text = p.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            for name, rx in PATTERNS.items():
                for m in rx.finditer(text):
                    hits.append(f"{p.relative_to(ROOT)}: {name}: {m.group(0)[:40]}")
        self.assertEqual(hits, [], "\n".join(hits))

    def test_images_have_no_metadata(self):
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "scrub_metadata.py"), "--check"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_no_credential_files(self):
        bad = [str(p) for p in ROOT.rglob("*") if p.is_file() and (p.name.startswith(".env") or p.suffix in (".pem", ".key", ".p12") or p.name.startswith("id_rsa"))]
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
