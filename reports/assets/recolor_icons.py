import sys
from pathlib import Path

DARK = "#1E1E26"


def recolor(folder: str, color: str, suffix: str) -> int:
    count = 0
    for src in Path(folder).rglob("*_dark.svg"):
        dst = src.with_name(src.name.replace("_dark.svg", f"_{suffix}.svg"))
        dst.write_text(src.read_text(encoding="utf-8").replace(DARK, color), encoding="utf-8")
        count += 1
    return count


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit('Usage: python recolor_icons.py <folder> "<#HEX>" <suffix>')
    print(f"Created {recolor(*sys.argv[1:])} files")
