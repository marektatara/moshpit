"""Realistic seat usage test (approved by Marek, 2026-12-07).

N Haiku backend agents work through a pool of small coding tasks (a function plus tests) in a
throwaway sample repo, for up to M minutes. Each agent takes the next task when it finishes one.
Samples the seat meter every 30 s. At the end it runs each task's tests in its worktree.
Run: uv run python spike/usage_test.py <sample repo dir> <out dir> [agents] [minutes] [start offset]
"""

import asyncio
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from moshpit import db
from moshpit.events import EventBus
from moshpit.runs.manager import RunManager
from moshpit.sync import sync_project
from moshpit.template import write_template
from moshpit.workers.base import Decision
from moshpit.workers.claude import ClaudeAdapter

REPO = Path(sys.argv[1]).resolve()
OUT = Path(sys.argv[2]).resolve()
N = int(sys.argv[3]) if len(sys.argv) > 3 else 10
MINUTES = float(sys.argv[4]) if len(sys.argv) > 4 else 15
PY = str(Path(sys.executable))  # the moshpit venv python, which has pytest
SAMPLE_S = 30

FUNCS = [
    ("slugify", "slugify(text: str) -> str: lowercase, words joined by '-', drop characters that are not letters, digits or spaces"),
    ("roman", "to_roman(n: int) -> str for 1..3999, and from_roman(s: str) -> int"),
    ("palindrome", "is_palindrome(text: str) -> bool, ignoring case, spaces and punctuation"),
    ("rle", "rle_encode(s: str) -> str ('aaab' -> 'a3b1') and rle_decode(s: str) -> str"),
    ("caesar", "caesar(text: str, shift: int) -> str, letters only, keeps case, wraps around"),
    ("wordcount", "word_count(text: str) -> dict[str, int], case-insensitive, ignores punctuation"),
    ("flatten", "flatten(items: list) -> list, flattens nested lists of any depth"),
    ("chunk", "chunk(items: list, size: int) -> list[list], raises ValueError if size < 1"),
    ("intervals", "merge_intervals(items: list[tuple[int, int]]) -> list[tuple[int, int]]"),
    ("duration", "parse_duration(s: str) -> int seconds, for strings like '1h30m', '45s', '2h5s'; ValueError on bad input"),
    ("luhn", "luhn_valid(number: str) -> bool, spaces allowed"),
    ("bsearch", "binary_search(items: list[int], target: int) -> int index or -1"),
    ("transpose", "transpose(matrix: list[list]) -> list[list], ValueError on ragged rows"),
    ("anagrams", "group_anagrams(words: list[str]) -> list[list[str]], groups in first-seen order"),
    ("snake", "camel_to_snake(name: str) -> str and snake_to_camel(name: str) -> str"),
    ("levenshtein", "levenshtein(a: str, b: str) -> int"),
    ("primes", "primes_up_to(n: int) -> list[int] using a sieve"),
    ("gcdlcm", "gcd(a: int, b: int) -> int and lcm(a: int, b: int) -> int, without the math module"),
    ("temperature", "c_to_f(c: float) -> float and f_to_c(f: float) -> float"),
    ("titlecase", "title_case(text: str, minor: set[str]) -> str, minor words stay lowercase except the first word"),
    ("dedupe", "dedupe(items: list) -> list, keeps the first occurrence order"),
    ("rotate", "rotate(items: list, k: int) -> list, k may be negative or larger than the length"),
    ("brackets", "balanced(s: str) -> bool for (), [] and {}"),
    ("numwords", "number_to_words(n: int) -> str for 0..999 in English, e.g. 'one hundred twenty-three'"),
    ("median", "median(values: list[float]) -> float, ValueError on empty list"),
    ("histogram", "histogram(values: list[int]) -> list[str], one line 'value: ###' per distinct value, sorted"),
    ("fizzbuzz", "fizzbuzz(n: int) -> list[str] for 1..n"),
    ("isbn", "isbn10_valid(s: str) -> bool, hyphens allowed, 'X' as last check digit"),
    ("vowels", "count_vowels(text: str) -> int and strip_vowels(text: str) -> str"),
    ("hexcolor", "hex_to_rgb(s: str) -> tuple[int, int, int] and rgb_to_hex(r, g, b) -> str, accepts '#abc' short form"),
    ("wrap", "wrap(text: str, width: int) -> list[str], never splits words shorter than width"),
    ("pascal", "pascal(n: int) -> list[list[int]], first n rows of Pascal's triangle"),
    ("bits", "count_bits(n: int) -> int and is_power_of_two(n: int) -> bool"),
    ("matrixmul", "matmul(a: list[list[int]], b: list[list[int]]) -> list[list[int]], ValueError on bad shapes"),
    ("queue2", "a class TwoStackQueue with push, pop (IndexError when empty) and __len__"),
    ("lru", "a class LRUCache(capacity) with get(key) -> value or None and put(key, value)"),
    ("csvline", "parse_csv_line(line: str) -> list[str], supports double-quoted fields with commas and \"\" escapes"),
    ("semver", "compare_semver(a: str, b: str) -> int (-1, 0, 1) for 'MAJOR.MINOR.PATCH'"),
    ("ipv4", "is_ipv4(s: str) -> bool, no leading zeros"),
    ("spiral", "spiral(matrix: list[list[int]]) -> list[int], clockwise from the top-left"),
]

BIG = [
    ("tokenizer", "tokenize(expr: str) -> list[str] and evaluate(expr: str) -> float for + - * / and parentheses, without eval()"),
    ("iniparse", "parse_ini(text: str) -> dict[str, dict[str, str]] with sections, comments (; and #) and ValueError on bad lines"),
    ("toposort", "toposort(graph: dict[str, list[str]]) -> list[str], raises ValueError naming a node on a cycle"),
    ("dijkstra", "shortest_path(graph: dict[str, dict[str, int]], start: str, end: str) -> tuple[int, list[str]]"),
    ("trie", "a class Trie with insert(word), contains(word) and complete(prefix, limit=10) -> sorted list"),
    ("tokenbucket", "a class TokenBucket(rate, capacity, clock) with allow() -> bool, using the injected clock for tests"),
    ("undo", "a class UndoStack with do(action), undo(), redo(), can_undo, can_redo; an action has apply() and revert()"),
    ("mdtable", "render_table(rows: list[dict]) -> str, a Markdown table with aligned columns and escaped pipes"),
    ("regexlite", "match(pattern: str, text: str) -> bool supporting literals, '.', '*', '^' and '$'"),
    ("querystring", "parse_qs(s: str) -> dict[str, list[str]] and build_qs(d: dict) -> str with percent-encoding"),
    ("cronnext", "next_run(expr: str, after: datetime) -> datetime for 'M H * * *' cron strings with '*', lists and steps"),
    ("bloom", "a class BloomFilter(size, hashes) with add(item) and might_contain(item), using hashlib"),
    ("determinant", "det(matrix: list[list[float]]) -> float for square matrices, ValueError otherwise"),
    ("inventory", "a class Inventory with add(sku, qty), remove(sku, qty) (ValueError when short), total_value(prices)"),
    ("jsonpath", "get_path(data, path: str) for dotted paths with list indexes like 'a.b[2].c', KeyError on a miss"),
]

TASK = ("Small coding task. In the repo root, create `{name}.py` with {spec}. Use only the standard "
        "library and add short docstrings. Create `tests/test_{name}.py` with at least 5 pytest tests "
        "(normal cases and edge cases). Run the tests with exactly this command: `{py} -m pytest -q "
        "tests/test_{name}.py`. Fix until they pass. Then commit with `git add -A` and `git commit -m "
        "\"Add {name}\"`. Finally call moshpit_done with a one-line summary and the commit hash. Do not "
        "touch other files.")

GIT_OK = ("git add", "git commit", "git status", "git diff", "git log", "git rev-parse")


class FilterGate:
    """Allows the test command and plain git; refuses everything else and counts it."""

    def __init__(self):
        self.calls, self.denied = 0, []

    async def request_decision(self, gate_point, role, action, context):
        self.calls += 1
        cmd = str((action.get("input") or {}).get("command", "")).strip()
        parts = [p.strip() for p in cmd.split("&&")]
        if parts and parts[0].startswith("cd "):
            parts = parts[1:]
        ok = action.get("tool") == "Bash" and bool(parts) and all(
            p.startswith(f"{PY} -m pytest") or p.startswith(GIT_OK) for p in parts)
        if not ok:
            self.denied.append({"point": gate_point, "tool": action.get("tool"), "cmd": cmd[:200]})
            return Decision(False, f"Not allowed. Use exactly `{PY} -m pytest -q tests/...` or plain git.")
        return Decision(True)

    async def decide(self, *a, **k):
        raise RuntimeError("not used")

    async def escalate(self, *a, **k):
        raise RuntimeError("not used")


def git(*args, cwd=REPO):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def make_repo() -> None:
    if REPO.exists():
        shutil.rmtree(REPO)
    (REPO / "tests").mkdir(parents=True)
    (REPO / "README.md").write_text("# usage sample\n\nThrowaway repo for the moshpit seat usage test.\n")
    (REPO / "conftest.py").write_text("")
    (REPO / "tests" / "__init__.py").write_text("")
    (REPO / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n.worktrees/\n")
    git("init", "-q", "-b", "main")
    write_template(REPO, "Usage sample", "usage")
    agents = REPO / ".moshpit" / "agents"
    for i in range(1, N + 1):
        (agents / f"A-{50 + i}.md").write_text(
            f"---\nid: A-{50 + i}\nstage_name: Shredder {i}\nrole: backend-dev\nstatus: active\n"
            f"created_by: moshpit\nsetup: {{}}\navatar:\n  seed: {50 + i}\n---\n")
    git("add", "-A")
    git("-c", "user.name=moshpit", "-c", "user.email=moshpit@localhost", "commit", "-q", "-m", "init")


def first_window(meter: list, name: str):
    return meter[0][name]["utilization"] if meter and meter[0].get(name) else None


async def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    make_repo()
    path = OUT / "usage.db"
    path.unlink(missing_ok=True)
    db.init_db(path)
    conn = db.connect(path)
    sync_project(conn, REPO)
    agent_ids = [f"A-{50 + i}" for i in range(1, N + 1)]
    setup = json.dumps({"model": "haiku", "tools": {"allow": ["Read", "Write", "Edit", "Glob", "Grep"], "deny": []},
                        "budget": {"usd_per_task": 0.5, "max_turns": 30}})
    for aid in agent_ids:
        conn.execute("UPDATE agent SET setup = ? WHERE project_id = 'usage' AND id = ?", (setup, aid))
    conn.execute("UPDATE project SET current_phase = 'build' WHERE id = 'usage'")
    conn.commit()

    gate = FilterGate()
    mgr = RunManager(path, EventBus(), ClaudeAdapter(), gate, OUT / "data")
    ALL = FUNCS + BIG

    def spec_for(n: int) -> tuple[str, str]:
        """Tasks past the first round repeat the pool (bigger tasks first), with new file names."""
        if n <= len(FUNCS):
            return FUNCS[n - 1]
        k = n - len(FUNCS) - 1
        name, spec = (BIG + FUNCS)[k % len(ALL)]
        return f"{name}_r{k // len(ALL) + 2}", spec
    current: dict[str, tuple[str, str, float]] = {}  # agent -> (task id, run id, start time)
    done: list[dict] = []
    names: dict[str, str] = {}
    samples: list[dict] = []
    t0 = time.time()
    deadline = t0 + MINUTES * 60
    hard_stop = deadline + 180  # let in-flight tasks finish, then stop

    next_n = [int(sys.argv[5]) if len(sys.argv) > 5 else 0]  # start offset: 40 skips the first round

    async def assign(aid: str) -> None:
        if time.time() >= deadline:
            return
        next_n[0] += 1
        n = next_n[0]
        name, spec = spec_for(n)
        with db.connect(path) as c2:
            c2.execute("INSERT INTO task (project_id, id, uid, phase_id, title, description, status, branch,"
                       " created_by, created_at) VALUES ('usage', ?, ?, 'build', ?, ?, 'ready', ?, 't', ?)",
                       (f"T-{n}", f"u{n}", f"Add {name}", TASK.format(name=name, spec=spec, py=PY),
                        f"task/T-{n}", db.now()))
            c2.commit()
        names[f"T-{n}"] = name
        r = await mgr.start_run("usage", aid, f"T-{n}")
        current[aid] = (f"T-{n}", r["id"], time.time())

    await asyncio.gather(*(assign(a) for a in agent_ids))
    next_sample = 0.0
    while True:
        await asyncio.sleep(2)
        now = time.time()
        for aid, (tid, rid, st) in list(current.items()):
            run = mgr.get_run("usage", rid)
            if run["state"] in ("running", "queued", "starting"):
                continue
            done.append({"agent": aid, "task": tid, "run": rid, "status": run["status"],
                         "exit_reason": run["exit_reason"], "seconds": round(now - st, 1),
                         "cost_usd": round((run["cost_estimate_usd_micro"] or 0) / 1e6, 4)})
            del current[aid]
            await assign(aid)
        if now >= next_sample:
            next_sample = now + SAMPLE_S
            m = mgr.meter()
            samples.append({"t": round(now - t0), "running": len(current), "done": len(done),
                            "queued": len(mgr.queued()), "meter": m})
            print(f"t={samples[-1]['t']}s running={len(current)} done={len(done)} "
                  f"5h={first_window(m, 'five_hour')} 7d={first_window(m, 'seven_day')}", flush=True)
            (OUT / "samples.json").write_text(json.dumps(samples, indent=1, default=str))
        if not current and now >= deadline:
            break
        if now >= hard_stop:
            break
    unfinished = [{"agent": a, "task": t, "run": r} for a, (t, r, _) in current.items()]
    await mgr.stop_all()
    samples.append({"t": round(time.time() - t0), "running": 0, "done": len(done), "queued": 0, "meter": mgr.meter()})

    # Check the work: do the tests pass in each task's worktree, and is there a commit?
    with db.connect(path) as c:
        wts = {r["id"]: (r["worktree_path"], r["base_commit"], r["status"]) for r in c.execute(
            "SELECT id, worktree_path, base_commit, status FROM task WHERE project_id = 'usage'")}
    for d in done:
        wt, base, tstatus = wts[d["task"]]
        d["task_status"] = tstatus
        name = names[d["task"]]
        try:
            d["commits"] = int(git("rev-list", "--count", f"{base}..HEAD", cwd=Path(wt)).strip())
        except Exception:
            d["commits"] = None
        tf = Path(wt) / "tests" / f"test_{name}.py"
        p = subprocess.run([PY, "-m", "pytest", "-q", str(tf)], cwd=wt, capture_output=True, text=True)
        d["tests_pass"] = p.returncode == 0
        d["tests_line"] = (p.stdout.strip().splitlines() or [""])[-1][:120]
        d["test_count"] = sum(1 for line in tf.read_text().splitlines()
                              if line.lstrip().startswith("def test_")) if tf.exists() else 0

    with db.connect(path) as c:
        rl = [json.loads(r["payload"]) for r in c.execute(
            "SELECT payload FROM run_event WHERE project_id = 'usage' AND kind = 'rate_limit'")]
        tokens = dict(c.execute("SELECT SUM(tokens_in) AS tin, SUM(tokens_out) AS tout, SUM(tokens_cache_read) AS cr,"
                                " SUM(tokens_cache_write) AS cw FROM usage_record WHERE project_id = 'usage'").fetchone())
    first = next((s["meter"] for s in samples if s["meter"]), None)
    summary = {
        "agents": N, "minutes_cap": MINUTES, "wall_s": round(time.time() - t0, 1),
        "tasks_started": next_n[0], "tasks_finished_runs": len(done), "unfinished_at_stop": unfinished,
        "tests_pass": sum(d["tests_pass"] for d in done), "with_commit": sum((d["commits"] or 0) > 0 for d in done),
        "in_review": sum(d["task_status"] == "review" for d in done),
        "exit_reasons": {str(k): sum(d["exit_reason"] == k for d in done) for k in {d["exit_reason"] for d in done}},
        "median_task_s": sorted(d["seconds"] for d in done)[len(done) // 2] if done else None,
        "cost_estimate_usd": round(sum(d["cost_usd"] for d in done), 3),
        "tokens": tokens, "gate_calls": gate.calls, "gate_denied": len(gate.denied),
        "rate_limit_events": len(rl), "rate_limit_statuses": sorted({str(e.get("status")) for e in rl}),
        "meter_first": first, "meter_last": samples[-1]["meter"],
    }
    (OUT / "samples.json").write_text(json.dumps(samples, indent=1, default=str))
    (OUT / "tasks.json").write_text(json.dumps(done, indent=1, default=str))
    (OUT / "denied.json").write_text(json.dumps(gate.denied, indent=1))
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2, default=str))
    print(json.dumps(summary, indent=2, default=str))


if __name__ == "__main__":  # never on import (pytest collects spike/ otherwise)
    asyncio.run(main())
