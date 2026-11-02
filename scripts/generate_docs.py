"""Include canonical repository documents and branding in the MkDocs build."""

from pathlib import Path

import mkdocs_gen_files

ROOT = Path(__file__).resolve().parents[1]

# These files remain authoritative at the repository root. Relative links to
# docs/ become site-local links when the pages are rendered inside docs/.
for source, destination in {
    "GLOSSARY.md": "glossary.md",
    "CONTRIBUTING.md": "contributing.md",
    "SECURITY.md": "security.md",
}.items():
    content = (ROOT / source).read_text(encoding="utf-8")
    with mkdocs_gen_files.open(destination, "w", encoding="utf-8") as page:
        page.write(content.replace("](docs/", "]("))
    mkdocs_gen_files.set_edit_path(destination, f"../{source}")

with mkdocs_gen_files.open("assets/markov.svg", "w", encoding="utf-8") as logo:
    logo.write((ROOT / "web/public/markov.svg").read_text(encoding="utf-8"))
