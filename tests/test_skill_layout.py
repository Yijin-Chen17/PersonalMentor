"""Check that the installed skill can be copied without the rest of the repo."""

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "personal-mentor"


class SkillLayoutTest(unittest.TestCase):
    def test_entrypoint(self):
        entry = SKILL / "SKILL.md"
        self.assertEqual(list((ROOT / "skills").rglob("SKILL.md")), [entry])
        header = entry.read_text(encoding="utf-8").split("---", 2)[1]
        self.assertIn(f"name: {SKILL.name}", header.splitlines())
        self.assertTrue((SKILL / "agents" / "openai.yaml").is_file())

    def test_package_links_are_portable(self):
        # Check exact spellings even on case-insensitive filesystems.
        files = {p for p in SKILL.rglob("*") if p.is_file()}
        pending = [SKILL / "SKILL.md"]
        seen = set()
        while pending:
            page = pending.pop()
            if page in seen:
                continue
            seen.add(page)
            if page.suffix != ".md":
                continue
            text = page.read_text(encoding="utf-8")
            for target in re.findall(r"\]\(([^)]+)\)", text):
                if target.startswith(("https://", "http://", "#")):
                    continue
                linked = (page.parent / target.split("#")[0]).resolve()
                self.assertIn(linked, files, f"{page.name} links to {target}")
                pending.append(linked)
        for directory in ("references", "scripts"):
            for path in (SKILL / directory).glob("*"):
                if path.is_file():
                    self.assertIn(path, seen, f"Unreachable skill resource: {path}")
