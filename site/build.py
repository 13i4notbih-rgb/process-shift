"""Assemble the static demo in out/site. It reuses the operator's replay screen unchanged.

python3 -B site/build.py && python3 -m http.server -d out/site
"""

import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = {
    "site": ("index.html", "site.css", "main.js", "source.js", "data/bpi-2019.json"),
    "ui/web": ("styles.css",),
    "ui/history": ("history.js", "history.css"),
}


def build(target: Path = ROOT / "out/site") -> Path:
    for folder, names in FILES.items():
        for name in names:
            path = target / name
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / folder / name, path)
    return target


if __name__ == "__main__":
    print(build())
