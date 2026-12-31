"""Checks the schedule file keeps the settings that stop two late runs clashing when they save."""
import os, yaml
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
wf = yaml.safe_load(open(os.path.join(ROOT, ".github/workflows/news_signal.yml")))
results = []
def check(name, ok):
    results.append(ok); print(("PASS " if ok else "FAIL ") + name)
steps = wf["jobs"]["log"]["steps"]
check("1 runs never overlap", wf.get("concurrency", {}).get("cancel-in-progress") is False)
check("2 each run starts from the newest files on main",
      steps[0]["uses"].startswith("actions/checkout") and steps[0].get("with", {}).get("ref") == "main")
check("3 the save step pulls before pushing", "git pull --rebase" in steps[-1]["run"])
print(f"\n{sum(results)} passed, {len(results) - sum(results)} failed")
raise SystemExit(0 if all(results) else 1)
