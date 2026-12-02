"""`jobagent doctor` - check that everything works on this laptop, before using a real resume.

Never applies to anything and costs nothing: the API key is checked with the free Models endpoint,
job boards are only read, and one test notification is shown.
"""
from __future__ import annotations

import importlib
import os
import platform
import shutil
import sys
from pathlib import Path

OK, WARN, FAIL = "OK  ", "WARN", "FAIL"

# Public boards used only to confirm the job-board APIs are reachable and still parse correctly.
SAMPLE_BOARDS = {"greenhouse": ["airbnb", "stripe", "figma", "discord"], "lever": ["palantir", "spotify", "plaid"]}


class Report:
    def __init__(self, out=print):
        self.rows: list[tuple[str, str, str]] = []
        self.out = out

    def add(self, status: str, name: str, detail: str = "") -> None:
        self.rows.append((status, name, detail))
        self.out(f"  [{status}] {name}" + (f" - {detail}" if detail else ""))

    @property
    def failures(self) -> int:
        return sum(1 for s, _, _ in self.rows if s == FAIL)

    @property
    def warnings(self) -> int:
        return sum(1 for s, _, _ in self.rows if s == WARN)


def check_python(r: Report) -> None:
    v = sys.version_info
    r.add(OK if v >= (3, 10) else FAIL, "Python", f"{v.major}.{v.minor}.{v.micro} at {sys.executable}"
          + ("" if v >= (3, 10) else " - need 3.10 or newer"))
    venv = sys.prefix != getattr(sys, "base_prefix", sys.prefix)
    if not venv:
        r.add(WARN, "Virtual environment", "not active - run .venv\\Scripts\\Activate.ps1 (Windows) "
              "or source .venv/bin/activate")


def check_packages(r: Report) -> None:
    missing = []
    for mod in ["anthropic", "pydantic", "yaml", "httpx", "pypdf", "docx", "playwright"]:
        try:
            importlib.import_module(mod)
        except ImportError:
            missing.append(mod)
    r.add(FAIL if missing else OK, "Python packages",
          f"missing {missing} - run: pip install -r requirements.txt" if missing else "all installed")


def check_browser(r: Report) -> None:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        r.add(FAIL, "Browser", "playwright not installed")
        return
    exe = os.environ.get("JOBAGENT_CHROME")
    try:
        with sync_playwright() as pw:
            b = pw.chromium.launch(headless=True, **({"executable_path": exe} if exe else {}))
            page = b.new_page()
            page.set_content("<input id=x>")
            page.fill("#x", "ok")
            ok = page.input_value("#x") == "ok"
            b.close()
        r.add(OK if ok else FAIL, "Browser (form filling)", "Chromium launches and fills forms")
    except Exception as e:  # noqa: BLE001
        msg = str(e).splitlines()[0][:150]
        r.add(FAIL, "Browser (form filling)", f"{msg} - run: playwright install chromium")


def check_config(r: Report, config_path: str) -> object | None:
    from .config import load_settings
    if not Path(config_path).exists():
        r.add(WARN, "config.yaml", "not found - copy config.example.yaml to config.yaml (defaults used for now)")
    try:
        s = load_settings(config_path)
    except Exception as e:  # noqa: BLE001
        r.add(FAIL, "config.yaml", f"invalid: {str(e)[:200]}")
        return None
    if Path(config_path).exists():
        todo = [k for k, v in s.apply.standard_answers.items() if k not in s.apply.real_answers()]
        r.add(WARN if todo else OK, "config.yaml",
              f"valid; still TODO in standard_answers: {', '.join(todo)}" if todo else "valid")
    for d in (s.data_dir, s.output_dir):
        try:
            Path(d).mkdir(parents=True, exist_ok=True)
            probe = Path(d) / ".write_test"
            probe.write_text("x")
            probe.unlink()
        except OSError as e:
            r.add(FAIL, f"Folder {d}", f"not writable: {e}")
    return s


def check_api_key(r: Report, model: str) -> None:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        has_file = Path(".env").exists()
        r.add(WARN, "Anthropic API key", "not set - add ANTHROPIC_API_KEY=... to the .env file "
              + ("(the .env file exists but has no key)" if has_file else "(create .env in this folder)")
              + ". Not needed for the demo.")
        return
    try:
        import anthropic
        client = anthropic.Anthropic(max_retries=1, timeout=20)
        m = client.models.retrieve(model)  # free call: validates the key and model access
        r.add(OK, "Anthropic API key", f"valid, model {m.id} available")
    except anthropic.AuthenticationError:
        r.add(FAIL, "Anthropic API key", "rejected - check the key in .env (console.anthropic.com)")
    except anthropic.NotFoundError:
        r.add(FAIL, "Anthropic API key", f"key works but model {model!r} isn't available to it - change `model:`")
    except anthropic.APIConnectionError:
        r.add(FAIL, "Anthropic API key", "could not reach api.anthropic.com (internet / firewall / proxy?)")
    except anthropic.APIStatusError as e:
        r.add(WARN, "Anthropic API key", f"API answered {e.status_code}: {e.message[:120]}")


def check_job_boards(r: Report) -> None:
    import httpx

    from . import sources
    for source, boards in SAMPLE_BOARDS.items():
        poll = (lambda b: sources.poll_greenhouse(b, with_content=False)) if source == "greenhouse" else sources.poll_lever
        connection_errors, tried = 0, []
        for b in boards:
            tried.append(b)
            try:
                jobs = poll(b)
            except sources.BoardNotFound:
                continue
            except (httpx.TransportError, OSError):
                connection_errors += 1
                continue
            except httpx.HTTPStatusError as e:
                r.add(FAIL, f"{source.title()} API", f"{b}: HTTP {e.response.status_code}")
                break
            except Exception as e:  # noqa: BLE001 - format changed?
                r.add(FAIL, f"{source.title()} API", f"{b}: could not parse response ({e})")
                break
            ok = all(j.title and j.url for j in jobs)
            r.add(OK if ok else WARN, f"{source.title()} API",
                  f"read {len(jobs)} live postings from '{b}'" + ("" if ok else " (some fields missing)"))
            break
        else:
            if connection_errors:
                r.add(FAIL, f"{source.title()} API", "can't connect - check internet / firewall / VPN")
            else:
                r.add(WARN, f"{source.title()} API", f"reachable, but sample boards {tried} not found (moved?)")


def check_notifications(r: Report, settings) -> None:
    from .notify import Notifier, NotifyConfig
    cfg = settings.notify if settings else NotifyConfig()
    if not cfg.desktop:
        r.add(WARN, "Desktop notifications", "turned off in config (notify.desktop: false)")
    else:
        res = Notifier(NotifyConfig(console=False, desktop=True)).send(
            "jobagent doctor", "If you can see this pop-up, job alerts will reach you.", url="https://github.com")
        r.add(OK if res.get("desktop") else FAIL, "Desktop notifications",
              "test pop-up sent - did you see it?" if res.get("desktop") else "could not show a pop-up (see warning)")
    extra = [c for c in Notifier(cfg).channels() if c not in ("console", "desktop")]
    if extra:
        r.add(OK, "Other alert channels", f"{', '.join(extra)} configured - test with: python -m jobagent notify-test")


def check_scheduler(r: Report) -> None:
    from .schedule import default_method
    method = default_method()
    tool = {"task-scheduler": "schtasks", "launchd": "launchctl", "cron": "crontab"}[method]
    found = shutil.which(tool)
    r.add(OK if found else WARN, "Scheduler", f"{method} ({tool}) available" if found else
          f"{tool} not found - `schedule install` won't work; use `watch` in a terminal instead")


def check_optional(r: Report) -> None:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    r.add(OK if soffice else WARN, "PDF resumes", "LibreOffice found" if soffice else
          "LibreOffice not installed - resumes are uploaded as .docx (fine for most forms)")


def run(config_path: str = "config.yaml", out=print, skip_network: bool = False) -> int:
    out(f"jobagent doctor - {platform.system()} {platform.release()}, folder {Path.cwd()}\n")
    r = Report(out)
    check_python(r)
    check_packages(r)
    settings = check_config(r, config_path)
    check_browser(r)
    if not skip_network:
        check_api_key(r, settings.model if settings else "claude-opus-5-5")
        check_job_boards(r)
    check_notifications(r, settings)
    check_scheduler(r)
    check_optional(r)
    out("")
    if r.failures:
        out(f"{r.failures} problem(s) to fix, {r.warnings} warning(s).")
    elif r.warnings:
        out(f"Ready, with {r.warnings} warning(s) worth a look.")
    else:
        out("Everything looks good.")
    out("Next: python demo/run_demo.py --watch --desktop   (random data, no API key, nothing real is applied to)")
    return 1 if r.failures else 0
