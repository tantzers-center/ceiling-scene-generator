"""Every tracked text file must use LF line endings.

``.gitattributes`` says ``* text=auto eol=lf``, and two things depend on it:

* ``studio/ceiling-scene-studio.html`` embeds the integration files as raw text and
  ``tests/test_studio.py`` compares them byte for byte, so a file that gains CRLF on
  disk silently breaks the "inlined verbatim" guarantee, and
* ``tests/test_dist.py`` does the same for the card bundle.

An editor (or a script writing text on Windows) that re-saves one of these files with
CRLF used to be caught only indirectly by those byte comparisons. This test names the
offending file instead.
"""

from __future__ import annotations

import pathlib
import unittest

from _harness import ROOT

SKIP_PARTS = {"node_modules", "__pycache__", ".git"}
BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".woff", ".woff2", ".zip", ".whl"}


def _text_files() -> list[pathlib.Path]:
    out: list[pathlib.Path] = []
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        if SKIP_PARTS & set(path.parts):
            continue
        if path.suffix.lower() in BINARY_SUFFIXES:
            continue
        out.append(path)
    return sorted(out)


class TestLineEndings(unittest.TestCase):
    def test_no_crlf_in_text_files(self) -> None:
        offenders = []
        for path in _text_files():
            data = path.read_bytes()
            if b"\r\n" in data:
                offenders.append(f"{path.relative_to(ROOT)} ({data.count(b'\\r\\n')} CRLF)")
        self.assertEqual(
            offenders,
            [],
            "these files must use LF endings (.gitattributes: eol=lf); an editor or a "
            "text-mode write re-introduced CRLF: " + ", ".join(offenders),
        )

    def test_every_file_ends_with_a_newline(self) -> None:
        missing = [
            str(path.relative_to(ROOT))
            for path in _text_files()
            if path.stat().st_size and not path.read_bytes().endswith(b"\n")
        ]
        self.assertEqual(missing, [], f"files without a trailing newline: {missing}")


if __name__ == "__main__":
    unittest.main()
