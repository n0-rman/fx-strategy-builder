#!/usr/bin/env python3
"""Group the loose files in your fx folder by type (data, weights, notebooks, docs, ...).

  python3 organize_fx.py ~/Desktop/fx            preview only, nothing moves
  python3 organize_fx.py ~/Desktop/fx --apply    move the files
  python3 organize_fx.py ~/Desktop/fx --undo     put everything back

Safe by default:
  - only loose files in the top level are touched; existing folders and hidden files are left alone
  - code (.py, .sh, ...) and project files (README, requirements.txt, ...) stay where they are
  - a file whose name appears inside another text/code file (for example a model path in a .py)
    is left in place so nothing breaks; add --move-referenced to move those too
  - every move is logged in .organize_undo.json so --undo can reverse it
"""
import argparse, json, shutil, sys
from pathlib import Path

GROUPS = {
    "data":      {".csv", ".tsv", ".parquet", ".feather", ".xlsx", ".xls", ".json", ".jsonl", ".npy", ".npz", ".h5", ".hdf5", ".db", ".sqlite"},
    "weights":   {".pt", ".pth", ".safetensors", ".ckpt", ".bin", ".onnx", ".pkl", ".pickle", ".joblib", ".gguf"},
    "notebooks": {".ipynb"},
    "web":       {".html", ".css", ".js", ".map"},
    "images":    {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico", ".icns"},
    "docs":      {".md", ".txt", ".pdf", ".docx", ".rtf"},
    "logs":      {".log"},
    "archives":  {".zip", ".tar", ".gz", ".tgz", ".7z", ".rar"},
}
KEEP = {"requirements.txt", "readme.md", "license", "makefile", "pyproject.toml", "package.json",
        "package-lock.json", "dockerfile", "environment.yml"}
TEXT = {".py", ".sh", ".ipynb", ".json", ".md", ".txt", ".html", ".js", ".yml", ".yaml", ".toml", ".cfg", ".ini"}
LOG = ".organize_undo.json"


def undo(log):
    if not log.exists():
        sys.exit("Nothing to undo.")
    for new, old in reversed(json.loads(log.read_text())):
        new, old = Path(new), Path(old)
        if new.exists() and not old.exists():
            shutil.move(str(new), str(old))
        try:
            new.parent.rmdir()          # only succeeds if the folder is now empty
        except OSError:
            pass
    log.unlink()
    print("Restored.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", nargs="?", default=".")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", action="store_true")
    ap.add_argument("--move-referenced", action="store_true")
    a = ap.parse_args()
    root = Path(a.folder).expanduser().resolve()
    log = root / LOG
    if a.undo:
        return undo(log)

    files = [p for p in root.iterdir() if p.is_file() and not p.name.startswith(".")]
    text = {p: p.read_text(errors="ignore") for p in files
            if p.suffix.lower() in TEXT and p.stat().st_size < 2_000_000}

    plan, pinned = [], []
    for p in files:
        group = next((g for g, ext in GROUPS.items() if p.suffix.lower() in ext), None)
        if not group or p.name.lower() in KEEP:
            continue
        if not a.move_referenced and any(p.name in t for q, t in text.items() if q != p):
            pinned.append(p)
            continue
        plan.append((p, root / group / p.name))

    for group in GROUPS:
        items = [(s, d) for s, d in plan if d.parent.name == group]
        if items:
            print(f"\n{group}/")
            for s, _ in items:
                print("   ", s.name)
    if pinned:
        print("\nLeft in place because other files mention them by name:")
        for p in pinned:
            print("   ", p.name)
    if not plan:
        return print("\nNothing to move.")
    if not a.apply:
        return print(f"\nPreview only: {len(plan)} files would move. Run again with --apply to do it.")

    moved = []
    for src, dst in plan:
        if dst.exists():
            print("skipped, already exists:", dst)
            continue
        dst.parent.mkdir(exist_ok=True)
        shutil.move(str(src), str(dst))
        moved.append([str(dst), str(src)])
    prev = json.loads(log.read_text()) if log.exists() else []
    log.write_text(json.dumps(prev + moved, indent=1))
    print(f"\nMoved {len(moved)} files. Undo with: python3 {Path(sys.argv[0]).name} {a.folder} --undo")


if __name__ == "__main__":
    main()
