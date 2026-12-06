"""Copy a clean, public-ready LoRaRead into a new folder (no git history, no private files), then scan it for leaks.

    python tools/make_release.py                          -> ../LoRaRead-release
    python tools/make_release.py --out D:/LoRaRead-public --repo-url https://github.com/<you>/LoRaRead

Only the ALLOW list is copied, and only files git would track (.gitignore'd files such as data/, config.toml and .venv are
never included). Afterwards every text file is scanned for:
  - built-in red flags (databases, config.toml, private notes), and
  - your own private strings, one per line, from tools/release_blocklist.txt (gitignored; never copied).
The script fails if anything is found, so you can fix it before publishing.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALLOW = [
    "loraread/", "tests/", "docs/", "assets/", "tools/", ".github/",
    "run_loraread.bat", "run_loraread.command", "run_loraread.sh",
    "requirements.txt", "requirements-dev.txt", "config.example.toml",
    "README.md", "LICENSE", "CHANGELOG.md", "CONTRIBUTING.md", "SECURITY.md",
    ".gitignore", ".gitattributes",
]
NEVER = {"tools/release_blocklist.txt", "savestate.md", "transcript.md", "config.toml"}
NEVER_SUFFIX = (".db", ".db-wal", ".db-shm", ".log", ".pyc")
TEXT_SUFFIX = {".py", ".md", ".txt", ".toml", ".html", ".js", ".css", ".svg", ".bat", ".sh", ".command", ".json", ".yml", ".yaml", ""}
PLACEHOLDER = "https://github.com/jeremyriel/LoRaRead"   # the repo URL used in the docs; --repo-url swaps it


def candidate_files() -> list[str]:
    out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                         capture_output=True, text=True, check=True).stdout.splitlines()
    files = []
    for f in out:
        if f in NEVER or f.endswith(NEVER_SUFFIX) or "__pycache__" in f:
            continue
        if any(f == a or (a.endswith("/") and f.startswith(a)) for a in ALLOW) and (ROOT / f).is_file():
            files.append(f)
    return sorted(files)


def load_blocklist() -> list[str]:
    p = ROOT / "tools" / "release_blocklist.txt"
    if not p.exists():
        print("note: tools/release_blocklist.txt not found - only the built-in checks run.\n"
              "      Add one private string per line (node IDs, hostnames, names, emails) for a full scan.")
        return []
    return [ln.strip() for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]


def scan(out: Path, blocked: list[str]) -> list[str]:
    problems = []
    for f in sorted(out.rglob("*")):
        if not f.is_file():
            continue
        rel = f.relative_to(out).as_posix()
        if rel.startswith(".git/"):
            continue                      # local git metadata (reflogs etc.) is never pushed
        if rel.endswith(NEVER_SUFFIX) or rel in NEVER:
            problems.append(f"{rel}: file must not be published")
        if f.suffix.lower() not in TEXT_SUFFIX:
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        low = text.lower()
        for s in blocked:
            if s.lower() in low:
                line = low[:low.index(s.lower())].count("\n") + 1
                problems.append(f"{rel}:{line}: contains a blocklisted string ({s[:3]}…)")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=str(ROOT.parent / "LoRaRead-release"), help="output folder (must be empty or absent)")
    ap.add_argument("--repo-url", help=f"replaces {PLACEHOLDER} in the docs")
    ap.add_argument("--force", action="store_true", help="delete the output folder first if it exists")
    ap.add_argument("--sync", action="store_true",
                    help="update an existing public-repo clone: replace every file but keep its .git (then review, commit, push)")
    args = ap.parse_args()

    out = Path(args.out).resolve()
    if out == ROOT or ROOT in out.parents:
        sys.exit("The output folder must be outside the project.")
    if args.sync:
        if not (out / ".git").is_dir():
            sys.exit(f"--sync needs a git clone of the public repo at {out}.")
        for child in out.iterdir():          # keep only the public repo's history; files come fresh from here
            if child.name != ".git":
                shutil.rmtree(child) if child.is_dir() else child.unlink()
    elif out.exists():
        if not args.force:
            sys.exit(f"{out} already exists. Use --force to replace it, or --sync to update a public-repo clone.")
        if (out / ".git").exists():
            sys.exit(f"{out} contains a .git folder. Use --sync to update it.")
        shutil.rmtree(out)

    files = candidate_files()
    for f in files:
        dst = out / f
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / f, dst)
        if args.repo_url and dst.suffix == ".md":
            t = dst.read_text(encoding="utf-8")
            if PLACEHOLDER in t:
                dst.write_text(t.replace(PLACEHOLDER, args.repo_url.rstrip("/")), encoding="utf-8")
    print(f"copied {len(files)} files to {out}")

    problems = scan(out, load_blocklist())
    if problems:
        print("\nLEAK SCAN FAILED - fix these before publishing:")
        for p in problems:
            print("  " + p)
        return 1
    print("leak scan: clean")
    if args.sync:
        print(f"""
Next steps (review before publishing):
  cd "{out}"
  git status && git diff --stat
  git add -A && git commit -m "Describe the update"
  git push""")
        return 0
    print(f"""
Next steps:
  cd "{out}"
  git init -b main
  git add -A
  git commit -m "LoRaRead 1.0.0"
  # create an empty public repo on GitHub, then:
  git remote add origin {(args.repo_url or PLACEHOLDER).rstrip("/")}.git
  git push -u origin main""")
    return 0


if __name__ == "__main__":
    sys.exit(main())
