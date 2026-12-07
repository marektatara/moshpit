"""Exit check of M3: a toy project goes from intake to one merged task, driven from the API.

Everything is driven over HTTP. The agents are scripted with the fake SDK client: they call the moshpit
tools (brief_update, design_write, plan_write, done, review_report) like the model would. Run with -s to
see the summary.
"""

from tests.flow_env import GOOD_ADD, MOCKUP, PLAN, builder, make_api


def test_toy_project_from_intake_to_one_merged_task(tmp_path, repo, monkeypatch):
    client, f = make_api(tmp_path, repo, monkeypatch)
    steps = []

    def step(text):
        steps.append(text)

    async def analyst(client, text, tools):
        if text.startswith("Intake for project"):
            await tools.brief_update("vision", "A function that adds two numbers.", False)
            await tools.brief_update("users", "Developers.", True)
        else:  # the human answered
            await tools.brief_update("vision", None, True)
            await tools.brief_update("scope", "One function, add(a, b).", True)
            await tools.brief_update("constraints", "Python 3, no dependencies.", True)
            await tools.brief_update("acceptance", "1. add(1, 2) returns 3.", True)

    async def designer(client, text, tools):
        await tools.design_write("home", MOCKUP if "asks for changes" not in text else MOCKUP.replace("Add", "Sum"), "Home")

    async def reviewer(client, text, tools):
        await tools.review_report("approve", "matches the spec", [])

    with client:
        f.ok(client.post("/v1/projects", json={"name": "Demo", "repo_path": str(repo)}), 201)
        f.script.on.update({"analyst": analyst, "designer": designer, "reviewer": reviewer,
                            "backend-dev": builder({"add.py": GOOD_ADD})})

        # Intake: chat, attachment, brief fills up, sign
        f.ok(f.post("/intake/messages", {"text": "I want an add function."}), 202)
        f.until(lambda: f.get("/brief").json()["required_complete"] == 1, "first answers")
        f.ok(f.post("/brief/material", params={"filename": "notes.md"}, content=b"# notes\n"), 201)
        f.ok(f.post("/intake/messages", {"text": "Python only. Scope is just add()."}), 202)
        b = f.until(lambda: (x := f.get("/brief").json())["required_complete"] == 5 and x, "brief complete")
        step(f"intake: brief {b['required_complete']}/{b['required_total']} complete, material {[m['name'] for m in b['material']]}")
        sign = f.ok(f.post("/brief/sign"), 201)["approval"]
        f.ok(f.decide(sign["id"]))
        assert f.phase()["design"] == "active"
        step(f"intake: brief signed ({sign['id']}), phase design active")

        # Design: v1, a pinned comment, request changes, v2, approve
        f.ok(f.post("/design/start"), 201)
        f.until(lambda: f.get("/design").json()["versions"][0]["screens"], "v1 screens")
        f.ok(f.post("/design/comments", {"screen": "home", "x": 40, "y": 60, "text": "Say Sum, not Add."}), 201)
        r = f.ok(f.post("/design/request-changes"), 201)
        f.until(lambda: "Design v2: home" in f.git("log", "--format=%s"), "v2 written and rendered")
        d = f.get("/design").json()
        step(f"design: versions {[v['version'] for v in d['versions']]}, v2 requested with {r['comments_sent']} comment, "
             f"png {(f.repo / '.moshpit/design/v2/home.png').exists()}")
        appr = f.ok(f.post("/design/approve", {"version": 2}), 201)["approval"]
        f.ok(f.decide(appr["id"]))
        assert f.phase()["build"] == "active" and f.get("/design").json()["accepted"] == 2
        step("design: v2 accepted, phase build active")

        # Build: plan, spec gate, assign, build, tests, review, merge gate, local merge
        ids = f.plan_and_approve_specs(PLAN)
        tid = ids[0]
        f.until(lambda: f.task(tid)["status"] == "ready", "spec approved")
        step(f"build: plan wrote {len(ids)} task(s), spec gate approved, {tid} ready (role {f.task(tid)['role_id']})")
        f.ok(f.post("/build/dispatch"))
        f.until(lambda: f.get(f"/tasks/{tid}/checks").json()["reviews"], "tests and review")
        c = f.get(f"/tasks/{tid}/checks").json()
        step(f"build: {tid} built by A-05, tests {[r['outcome'] for r in c['results']]}, review {[r['verdict'] for r in c['reviews']]}")
        m = f.ok(f.post(f"/tasks/{tid}/merge-request"), 201)
        done = f.ok(f.decide(m["approval"]["id"]))
        assert done["effects"]["merge"]["outcome"] == "merged"
        step(f"build: merge gate approved, merged {done['effects']['merge']['commit'][:8]} into main (local, no push)")

        assert f.task(tid)["status"] == "done"
        assert (f.repo / "add.py").read_text() == GOOD_ADD
        assert f.git("log", "--merges", "--format=%s").startswith(f"Merge task/{tid}")
        assert f.git("remote") == ""
        assert f.get("/roadmap").json()["milestones"][0]["status"] == "done"
        acts = [a["action"] for a in f.get("/audit", params={"limit": 200}).json()["items"]]
        for a in ("updated brief section", "advanced phase", "wrote mockup", "wrote plan", "ran tests", "reported review", "merged task"):
            assert a in acts, a

    print("\nM3 exit check: intake -> design -> build -> merged task")
    for s in steps:
        print("  " + s)
