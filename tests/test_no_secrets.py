"""The repository is public. Fail loudly if anything that looks like a key or token is in a tracked file.
(Leaked trading keys have cost bot users millions, e.g. the 3Commas leak in 2022.)"""
import os, re, subprocess, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATTERNS = {
    "OANDA token": re.compile(r"\b[0-9a-f]{32}-[0-9a-f]{32}\b"),
    "Anthropic key": re.compile(r"sk-ant-[A-Za-z0-9_-]{10,}"),
    "GitHub token": re.compile(r"\b(ghp|gho|ghs|github_pat)_[A-Za-z0-9_]{20,}"),
    "bearer token in text": re.compile(r"Bearer [A-Za-z0-9._-]{30,}"),
    "live OANDA server": re.compile(r"api-fxtrade\.oanda\.com"),
}
files = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout.split()
found = []
for f in files:
    if f == "tests/test_no_secrets.py" or f.endswith(".png"):
        continue
    try:
        text = open(os.path.join(ROOT, f), encoding="utf-8", errors="ignore").read()
    except OSError:
        continue
    for name, rx in PATTERNS.items():
        if rx.search(text):
            found.append(f"{f}: {name}")
print("\n".join(found) if found else f"checked {len(files)} files")
print(f"\n{1 if not found else 0} passed, {len(found)} failed")
sys.exit(1 if found else 0)
