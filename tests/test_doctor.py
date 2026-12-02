"""`jobagent doctor` checks, with network / API faked."""
import httpx
import pytest

from jobagent import doctor, sources
from jobagent.models import JobPosting


def _job(b):
    return JobPosting(source="greenhouse", source_id=f"{b}/1", company=b, title="Engineer", url="https://x")


def test_job_boards_ok_skips_moved_boards(monkeypatch):
    def gh(b, with_content=True):
        if b == "airbnb":
            raise sources.BoardNotFound(b)
        return [_job(b)] * 3
    monkeypatch.setattr(sources, "poll_greenhouse", gh)
    monkeypatch.setattr(sources, "poll_lever", lambda c: [_job(c)])
    r = doctor.Report(out=lambda *_: None)
    doctor.check_job_boards(r)
    assert [(s, n) for s, n, _ in r.rows] == [(doctor.OK, "Greenhouse API"), (doctor.OK, "Lever API")]
    assert "'stripe'" in r.rows[0][2]


def test_job_boards_offline(monkeypatch):
    def down(*a, **k):
        raise httpx.ConnectError("no route")
    monkeypatch.setattr(sources, "poll_greenhouse", down)
    monkeypatch.setattr(sources, "poll_lever", down)
    r = doctor.Report(out=lambda *_: None)
    doctor.check_job_boards(r)
    assert r.failures == 2 and "internet" in r.rows[0][2]


def test_api_key_states(monkeypatch, tmp_path):
    import anthropic
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    r = doctor.Report(out=lambda *_: None)
    doctor.check_api_key(r, "claude-opus-5-5")
    assert r.rows[-1][0] == doctor.WARN and "Not needed for the demo" in r.rows[-1][2]

    monkeypatch.setenv("ANTHROPIC_API_KEY", "bad")
    req = httpx.Request("GET", "https://api.anthropic.com/v1/models/x")
    class Models:
        def retrieve(self, m):
            raise anthropic.AuthenticationError("bad key", response=httpx.Response(401, request=req), body=None)
    class Client:
        def __init__(self, **k):
            self.models = Models()
    monkeypatch.setattr(anthropic, "Anthropic", Client)
    doctor.check_api_key(r, "claude-opus-5-5")
    assert r.rows[-1][0] == doctor.FAIL and "rejected" in r.rows[-1][2]


def test_full_run_offline_mode(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.yaml").write_text("notify:\n  desktop: false\n")
    code = doctor.run("config.yaml", skip_network=True)
    out = capsys.readouterr().out
    assert "Python packages" in out and "Browser" in out and "Scheduler" in out
    assert code in (0, 1)
