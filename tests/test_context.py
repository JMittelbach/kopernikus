"""What the model learns about a project (agent.environment), documents in read_file, and
the hints edit_file gives when old_text does not match."""
import json
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

from kopernikus import agent
from kopernikus.tools import ToolError, Workspace, apply_edit, run_tool

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


class TempDir(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, files: dict, base: Path | None = None):
        for name, text in files.items():
            p = (base or self.root) / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)


class HowTestsRunTest(TempDir):
    def hint(self, files):
        self.put(files)
        return agent.how_tests_run(self.root)

    def test_node_and_its_package_managers(self):
        self.assertEqual(self.hint({"package.json": json.dumps({"scripts": {"test": "jest"}})}),
                         "`npm test` (package.json)")
        self.assertEqual(self.hint({"pnpm-lock.yaml": ""}), "`pnpm test` (package.json)")

    def test_package_json_without_tests_falls_through(self):
        self.assertEqual(self.hint({"package.json": '{"scripts": {"build": "tsc"}}',
                                    "Makefile": "build:\n\tcc x.c\n\ntest:\n\t./run\n"}), "`make test`")

    def test_broken_package_json(self):
        self.assertEqual(self.hint({"package.json": "{"}), "")

    def test_rust_and_go(self):
        self.assertEqual(self.hint({"Cargo.toml": "[package]\n"}), "`cargo test`")

    def test_go(self):
        self.assertEqual(self.hint({"go.mod": "module x\n"}), "`go test ./...`")

    def test_python(self):
        self.assertEqual(self.hint({"test_calc.py": ""}), "`python3 -m unittest` (test files in the top folder)")
        self.assertEqual(self.hint({"tests/test_a.py": ""}),
                         "`python3 -m unittest discover -s tests` (or pytest, if installed)")
        self.assertEqual(self.hint({"pyproject.toml": "[tool.pytest.ini_options]\naddopts = '-q'\n"}),
                         "`python3 -m pytest` (pytest is configured)")

    def test_r_package(self):
        self.put({"DESCRIPTION": "Package: x\n"})
        (self.root / "tests" / "testthat").mkdir(parents=True)
        self.assertEqual(agent.how_tests_run(self.root), "`Rscript -e 'testthat::test_local()'`")

    def test_nothing_known(self):
        self.assertEqual(self.hint({"notes.txt": "hello"}), "")


class ProjectInstructionsTest(TempDir):
    def test_agents_and_kopernikus_notes(self):
        self.put({"AGENTS.md": "Use tabs.", "KOPERNIKUS.md": "Run make check.", "CLAUDE.md": "ignored"})
        self.assertEqual(agent.project_instructions(self.root),
                         "From AGENTS.md:\nUse tabs.\n\nFrom KOPERNIKUS.md:\nRun make check.")

    def test_claude_notes_only_when_there_are_no_others(self):
        self.put({"CLAUDE.md": "Prefer small commits."})
        self.assertEqual(agent.project_instructions(self.root), "From CLAUDE.md:\nPrefer small commits.")

    def test_repository_top_and_subfolder(self):
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        sub = self.root / "pkg"
        self.put({"AGENTS.md": "Top rules."})
        self.put({"AGENTS.md": "Package rules."}, sub)
        text = agent.project_instructions(sub)
        self.assertEqual(text, f"From {self.root / 'AGENTS.md'}:\nTop rules.\n\nFrom AGENTS.md:\nPackage rules.")

    def test_long_notes_are_cut(self):
        self.put({"AGENTS.md": "\n".join(f"rule {i}: " + "x" * 60 for i in range(400))})
        text = agent.project_instructions(self.root)
        self.assertLess(len(text), agent.MAX_INSTRUCTIONS + 200)
        self.assertTrue(text.endswith("[… cut; read AGENTS.md for the rest]"))

    def test_environment_tells_the_model(self):
        self.put({"AGENTS.md": "Answer in English.", "test_x.py": ""})
        env = agent.environment(self.root, model="Qwen3.5 9B")
        self.assertIn("Model: Qwen3.5 9B, running locally on this computer", env)
        self.assertIn("Tests: probably `python3 -m unittest` (test files in the top folder)", env)
        self.assertIn("<project_instructions>", env)
        self.assertIn("Follow them unless the user asks otherwise.", env)
        self.assertIn("From AGENTS.md:\nAnswer in English.", env)
        self.assertTrue(env.rstrip().endswith("</project_instructions>"))

    def test_environment_without_extras(self):
        env = agent.environment(self.root)
        self.assertNotIn("Model:", env)
        self.assertNotIn("Tests:", env)
        self.assertNotIn("project_instructions", env)


class EditHintTest(unittest.TestCase):
    CODE = ("def total(values):\n    result = 0\n    for v in values:\n        result += v\n"
            "    return result\n\n\ndef mean(values):\n    return total(values) / len(values)\n")

    def error(self, text, old):
        with self.assertRaises(ToolError) as e:
            apply_edit(text, old, "x", "calc.py")
        return str(e.exception)

    def test_duplicates_name_their_lines(self):
        msg = self.error("x = 1\ny = 2\nx = 1\n", "x = 1")
        self.assertIn("occurs 2 times in calc.py (lines 1, 3)", msg)

    def test_duplicates_ignoring_indentation_name_their_lines(self):
        msg = self.error("if a:\n    go()\nif b:\n    go()\n", "\tgo()")
        self.assertIn("matches 2 places in calc.py (lines 2, 4)", msg)

    def test_the_most_similar_lines_are_shown(self):
        msg = self.error(self.CODE, 'def total(values):\n    """Add them up."""\n    result = 0\n')
        self.assertIn("The most similar lines are below", msg)
        self.assertIn("    1\tdef total(values):", msg)
        self.assertIn("    2\t    result = 0", msg)
        self.assertNotIn("def mean", msg)

    def test_nothing_similar(self):
        msg = self.error(self.CODE, "class Spaceship:\n    warp = 9\n")
        self.assertIn("Read the file again and copy the lines exactly.", msg)

    def test_exact_and_indentation_matches_still_work(self):
        new, line, note = apply_edit(self.CODE, "    return result\n", "    return int(result)\n", "calc.py")
        self.assertIn("return int(result)", new)
        self.assertEqual((line, note), (5, ""))
        new, line, note = apply_edit(self.CODE, "for v in values:\n    result += v", "for v in values:\n    result -= v", "calc.py")
        self.assertIn("        result -= v", new)
        self.assertEqual((line, note), (3, " (matched ignoring indentation)"))


class ReadDocumentTest(TempDir):
    def setUp(self):
        super().setUp()
        with zipfile.ZipFile(self.root / "report.docx", "w") as z:
            z.writestr("word/document.xml", f'<w:document xmlns:w="{W}"><w:body>'
                       '<w:p><w:r><w:t>Results</w:t></w:r></w:p>'
                       '<w:p><w:r><w:t>Mean 4.2</w:t></w:r></w:p></w:body></w:document>')
        self.ws = Workspace(str(self.root))

    def test_word_file_as_numbered_lines(self):
        r = run_tool(self.ws, "read_file", {"path": "report.docx"})
        self.assertTrue(r.ok, r.content)
        self.assertTrue(r.content.startswith("    1\tResults\n    2\tMean 4.2\n"))
        self.assertIn("text of a Word document, lines 1-2 of 2", r.content)
        self.assertIn("The edit tools cannot change this file type.", r.content)

    def test_line_range(self):
        r = run_tool(self.ws, "read_file", {"path": "report.docx", "start_line": 2})
        self.assertTrue(r.content.startswith("    2\tMean 4.2"))
        r = run_tool(self.ws, "read_file", {"path": "report.docx", "start_line": 9})
        self.assertFalse(r.ok)
        self.assertIn("has only 2 lines", r.content)

    def test_unreadable_document(self):
        (self.root / "broken.docx").write_bytes(b"not a zip")
        r = run_tool(self.ws, "read_file", {"path": "broken.docx"})
        self.assertFalse(r.ok)
        self.assertIn("no text found", r.content)


if __name__ == "__main__":
    unittest.main()
