from moshpit.gates.engine import Policy, Rule, decide_mode, match_action, preview


def pol(*rules, default="human", lead="lead", cap=None):
    return Policy(rules=list(rules), default_mode=default, lead_role=lead, budget_cap=cap)


def r(gate, mode, role=None, pattern=None, reviewer=None):
    return Rule(gate=gate, mode=mode, role_id=role, action_pattern=pattern, reviewer_role=reviewer)


def mode(policy, gate, **kw):
    return decide_mode(policy, gate, **kw).mode


def test_match_action():
    assert match_action("Bash(git push*)", "Bash(git push origin main)")
    assert not match_action("Bash(git push*)", "Bash(git pull)")
    assert match_action("WebFetch", "WebFetch(https://x.y)")
    assert match_action("WebFetch", "WebFetch")
    assert not match_action("WebFetch", "WebSearch(q)")
    assert match_action("Bash", "Bash(ls)")
    assert match_action("Bash(git push:*)", "Bash(git push origin)")
    assert not match_action("Bash(ls)", None)


def test_project_default_and_gate_default():
    p = pol(r("spec", "lead"), default="auto")
    assert mode(p, "spec") == "lead"
    assert mode(p, "merge") == "auto"  # no rule: project default


def test_resolution_order():
    p = pol(
        r("risky", "human", pattern="Bash(git push*)"),
        r("risky", "auto", role="dev", pattern="Bash(git push*)"),
        r("risky", "lead", role="dev"),
        r("risky", "deny", pattern="Bash(rm -rf*)"),
        r("risky", "human"),
    )
    push = "Bash(git push origin)"
    assert decide_mode(p, "risky", role="dev", action=push).level == 1
    assert mode(p, "risky", role="dev", action=push) == "auto"        # role + action
    assert mode(p, "risky", role="qa", action=push) == "human"        # action
    assert mode(p, "risky", role="dev", action="Bash(ls)") == "lead"  # role override
    assert mode(p, "risky", role="qa", action="Bash(ls)") == "human"  # project default
    assert decide_mode(p, "risky", role="qa", action="Bash(ls)").level == 4
    assert mode(p, "risky", role="dev", action="Bash(rm -rf /x)") == "deny"  # action beats role override


def test_most_specific_pattern_wins_then_stricter():
    p = pol(r("risky", "auto", pattern="Bash(git*)"), r("risky", "human", pattern="Bash(git push*)"))
    assert mode(p, "risky", action="Bash(git push x)") == "human"
    assert mode(p, "risky", action="Bash(git log)") == "auto"
    tie = pol(r("risky", "auto", pattern="Bash(git*)"), r("risky", "deny", pattern="Bash(git*)"))
    assert mode(tie, "risky", action="Bash(git x)") == "deny"
    tie = pol(r("spec", "auto"), r("spec", "lead"))
    assert mode(tie, "spec") == "lead"
    tie = pol(r("spec", "reviewer", role="dev"), r("spec", "lead", role="dev"))
    assert decide_mode(tie, "spec", role="dev").configured_mode == "lead"
    tie = pol(r("spec", "reviewer"), r("spec", "auto"))
    assert decide_mode(tie, "spec").configured_mode == "reviewer"


def test_reviewer_is_human_in_v0_but_configured_kept():
    p = pol(r("merge", "reviewer", role="docs", reviewer="reviewer"))
    d = decide_mode(p, "merge", role="docs")
    assert d.configured_mode == "reviewer" and d.mode == "human" and d.reviewer_role == "reviewer"


def test_deny_is_final():
    p = pol(r("risky", "deny", pattern="Bash(rm -rf*)"))
    for autonomy in ("supervised", "autonomous"):
        d = decide_mode(p, "risky", action="Bash(rm -rf /)", autonomy=autonomy)
        assert d.mode == "deny" and d.configured_mode == "deny"
    lead = decide_mode(p, "risky", role="lead", action="Bash(rm -rf /)")
    assert lead.mode == "deny"


def test_autonomy_human_becomes_lead():
    p = pol(r("spec", "human"), r("merge", "auto"), r("role", "lead"))
    d = decide_mode(p, "spec", autonomy="autonomous")
    assert d.configured_mode == "human" and d.mode == "lead"
    assert mode(p, "spec", autonomy="supervised") == "human"
    assert mode(p, "merge", autonomy="autonomous") == "auto"
    assert mode(p, "role", autonomy="autonomous") == "lead"


def test_self_approval_guard_supervised():
    p = pol(r("risky", "lead"))
    d = decide_mode(p, "risky", role="lead", action="Bash(x)")
    assert d.configured_mode == "lead" and d.mode == "human" and not d.refused
    # other agents still go to the lead
    assert mode(p, "risky", role="dev", action="Bash(x)") == "lead"


def test_self_approval_guard_autonomous_refuses():
    p = pol(r("risky", "lead"))
    d = decide_mode(p, "risky", role="lead", action="Bash(x)", autonomy="autonomous")
    assert d.mode == "deny" and d.refused and "own request" in d.reason


def test_lead_human_gate_in_autonomous_is_refused_not_self_decided():
    p = pol(r("spec", "human"))
    d = decide_mode(p, "spec", role="lead", autonomy="autonomous")
    assert d.mode == "deny" and d.refused
    assert mode(p, "spec", role="lead", autonomy="supervised") == "human"


def test_lead_rule_auto_passes_guard():
    p = pol(r("risky", "auto", role="lead", pattern="Bash(ls*)"), r("risky", "lead"))
    for autonomy in ("supervised", "autonomous"):
        assert mode(p, "risky", role="lead", action="Bash(ls -l)", autonomy=autonomy) == "auto"


def test_budget_cap():
    p = pol(r("budget", "lead"), cap={"usd_per_task": 20, "gpu_hours_per_task": 8})
    assert mode(p, "budget", amount={"usd_per_task": 15}) == "lead"
    assert mode(p, "budget", amount={"usd_per_task": 25}) == "human"
    d = decide_mode(p, "budget", amount={"usd_per_task": 25}, autonomy="autonomous")
    assert d.mode == "deny" and d.refused and "cap" in d.reason
    # human mode is not touched by the cap
    p2 = pol(r("budget", "human"), cap={"usd_per_task": 20})
    assert mode(p2, "budget", amount={"usd_per_task": 99}) == "human"
    # no cap configured: no limit
    assert mode(pol(r("budget", "lead")), "budget", amount={"usd_per_task": 999}) == "lead"


def test_preview():
    p = pol(r("risky", "human", pattern="Bash(git push*)"),
            r("risky", "auto", role="dev", pattern="Bash(git push*)"))
    out = preview(p, gate="risky", role="dev", action="Bash(git push)", autonomy="supervised")
    assert out["decider"] == "auto" and out["configured_mode"] == "auto" and out["level"] == 1
    out = preview(p, gate="risky", role="qa", action="Bash(git push)", autonomy="autonomous")
    assert out["decider"] == "lead" and out["configured_mode"] == "human"
