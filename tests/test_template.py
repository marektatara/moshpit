import pytest

from moshpit.loader import load_definition
from moshpit.template import TemplateError, slugify, write_template
from tests.conftest import run_git

ROLES = {"lead", "analyst", "designer", "planner", "backend-dev", "frontend-dev", "reviewer", "qa",
         "devops", "docs-writer", "agentic-engineer"}


def test_slugify():
    assert slugify("My Cool App!") == "my-cool-app"
    with pytest.raises(TemplateError):
        slugify("!!!")


def test_template_writes_valid_definition_and_commits(repo):
    pid = write_template(repo, "Demo App")
    assert pid == "demo-app"
    d = load_definition(repo)
    assert d.project.name == "Demo App"
    assert [p.id for p in d.project.phases] == ["intake", "design", "build"]
    assert d.project.current_phase == "intake"
    assert d.project.limits.max_parallel_agents == 30
    assert d.project.limits.queue_at == 0.85
    assert set(d.roles) == ROLES
    assert set(d.rule_sets) == {"process", "security"}
    assert run_git(repo, "log", "-1", "--format=%s") == "Add moshpit project definition"
    assert run_git(repo, "status", "--porcelain") == ""


def test_roles_have_label_band_avatar_and_empty_mcp(repo):
    write_template(repo, "x")
    for r in load_definition(repo).roles.values():
        assert r.label and r.band_name
        assert r.avatar_family.base and r.avatar_family.color and r.avatar_family.glyph
        assert r.mcp_servers == []


def test_one_agent_per_role_with_stage_names(repo):
    d = load_definition((write_template(repo, "x"), repo)[1])
    assert sorted(a.role for a in d.agents.values()) == sorted(ROLES)
    assert len({a.stage_name for a in d.agents.values()}) == 11


def test_new_roles_agents_and_build_phase(repo):
    write_template(repo, "x")
    d = load_definition(repo)
    new = {"devops": ("DEVOPS", "Amp Room", "Rollback Riot"), "docs-writer": ("DOCS", "Liner Notes", "Liner Lou"),
           "agentic-engineer": ("AGENTIC", "Synths", "Prompt Injection")}
    stage = {a.role: a.stage_name for a in d.agents.values()}
    for rid, (label, band, name) in new.items():
        assert (d.roles[rid].label, d.roles[rid].band_name, stage[rid]) == (label, band, name)
    families = [(r.avatar_family.color, r.avatar_family.glyph) for r in d.roles.values()]
    assert len(set(families)) == 11
    build = next(p for p in d.project.phases if p.id == "build")
    assert {"devops", "docs-writer", "agentic-engineer"} <= set(build.roles)
    assert "eval suite" in d.roles["agentic-engineer"].prompt


def test_gate_defaults(repo):
    write_template(repo, "x")
    g = load_definition(repo).gates
    assert g.autonomy == "supervised" and g.lead_role == "lead"
    assert g.gates["phase"].mode == g.gates["spec"].mode == g.gates["merge"].mode == "human"
    assert g.gates["risky"].actions["Bash(rm -rf*)"] == "deny"
    assert "Bash(git push*)" in g.gates["risky"].actions


def test_name_with_quotes_is_safe(repo):
    write_template(repo, 'Say "hi": a #1')
    assert load_definition(repo).project.name == 'Say "hi": a #1'


def test_refuses_existing_and_non_git(repo, tmp_path):
    write_template(repo, "x")
    with pytest.raises(TemplateError, match="already exists"):
        write_template(repo, "x")
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(TemplateError, match="not a git"):
        write_template(plain, "x")
