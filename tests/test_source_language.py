import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.check_repo import ROOT, check_credentials, check_language, is_study_file


class SourceLanguageTest(unittest.TestCase):
    def test_comments_literals_and_encoded_labels_are_checked_with_line_numbers(self):
        word = chr(0x4e2d) + chr(0x6587)
        for label in (word, json.dumps(word), json.dumps(chr(0x20000)),
                      r"\u{" + "20000}", "&#" + str(ord(word[0])) + ";"):
            with self.subTest(label=label):
                with self.assertRaisesRegex(ValueError, "example.ts:2:"):
                    check_language(ROOT / "example.ts", "const n = 1;\n// " + label)

    def test_english_manual_keeps_language_links_in_english(self):
        label = chr(0x4e2d) + chr(0x6587)
        for link in (f"[{label}](manual.zh-CN.md)", f'<a href="manual.zh-CN.md">{label}</a>'):
            with self.subTest(link=link), self.assertRaisesRegex(ValueError, "manual.en.md:1:"):
                check_language(ROOT / "manual.en.md", link)

    def test_technical_unicode_ranges_and_archived_text_are_preserved(self):
        check_language(ROOT / "example.ts", "const formula = 'Δt × σ';")
        endpoints = [json.dumps(chr(i))[1:-1] for i in (0x4e00, 0x9fff)]
        check_language(ROOT / "example.ts", "const pattern = /[" + "-".join(endpoints) + "]/u;")
        check_language(ROOT / "verification/archive.json", json.dumps(chr(0x4e2d)))

    def test_localized_manual_checks_fences_and_inline_examples(self):
        path = ROOT / "docs/manual.zh-CN.md"
        word = chr(0x4e2d)
        check_language(path, word + " `run --help`\n~~~~sh\n# Run from the checkout.\n~~~~")
        for sample, number in (("~~~~sh\n# " + word + "\n~~~~", 3),
                               (word + " ``run " + word + "``", 2)):
            with self.subTest(sample=sample):
                with self.assertRaisesRegex(ValueError, f"manual.zh-CN.md:{number}:"):
                    check_language(path, word + "\n" + sample)

    def test_a_record_may_quote_a_person_and_nothing_else_in_another_language(self):
        path, word = ROOT / "verification/study/PROTOCOL.md", chr(0x4e2d)
        check_language(path, f'The order of the day ("{word}, run it").')
        check_language(path, f'He said "{word}" about `run --help` and "{word}" again.')
        for sample in (word, f'"quoted" {word} "quoted"', f'An open quote "{word}\nends here"', f'Run `print("{word}")`.',
                       f'"a" ``echo "{word}"`` "b"'):
            with self.subTest(sample=sample), self.assertRaisesRegex(ValueError, "PROTOCOL.md:1:"):
                check_language(path, sample)
        with self.assertRaisesRegex(ValueError, "PROTOCOL.md:2:"):
            check_language(path, f'```python\nprint("{word}")\n```')
        with self.assertRaisesRegex(ValueError, "README.md:1:"):
            check_language(ROOT / "docs/README.md", f'"{word}"')

    def test_figures_and_compressed_records_belong_to_studies_and_match_their_suffix(self):
        with TemporaryDirectory() as folder, patch("scripts.check_repo.ROOT", Path(folder)):
            def write(name, data):
                path = Path(folder) / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                return path
            self.assertTrue(is_study_file(write("papers/study/figure.pdf", b"%PDF-1.5")))
            self.assertTrue(is_study_file(write("verification/study/rows.json.gz", b"\x1f\x8b\x08\x00")))
            self.assertFalse(is_study_file(write("papers/study/main.tex", b"text")))
            self.assertFalse(is_study_file(write("dozo/figure.pdf", b"%PDF-1.5")))
            with self.assertRaises(AssertionError):
                is_study_file(write("papers/study/key.pdf", b"-----BEGIN"))
            key = b"-----BEGIN OPENSSH " + b"PRIVATE KEY-----"
            check_credentials(write("verification/study/clean.json.gz", gzip.compress(b"x" * 3_000_000)))
            for name, data in (("figure.pdf", b"%PDF-1.5 " + key), ("rows.json.gz", gzip.compress(b"x" * 1_048_570 + key)),
                               ("log.tgz", gzip.compress(b"token gh" + b"p_" + b"a" * 36))):
                with self.subTest(name=name), self.assertRaises(AssertionError):
                    check_credentials(write("verification/study/" + name, data))
