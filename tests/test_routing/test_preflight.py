from __future__ import annotations

from openharness.routing.preflight import (
    backends_present,
    check_prerequisites,
    format_preflight_report,
)


def _which_factory(present: set[str]):
    def which(name: str) -> str | None:
        return f"/usr/local/bin/{name}" if name in present else None

    return which


def test_all_present_reports_ready():
    items = check_prerequisites(
        which=_which_factory({"claude", "agy", "npx"}),
        skillopt_finder=lambda: (["skillopt-sleep"], None),
    )
    by_name = {it.name: it for it in items}
    assert by_name["claude"].present
    assert by_name["agy"].present
    assert by_name["skillopt-sleep"].present
    assert by_name["npx"].present
    assert backends_present(items) == 2
    assert "Routing ready" in format_preflight_report(items)


def test_missing_backend_shows_remediation():
    # Only agy present; claude and skillopt missing.
    items = check_prerequisites(
        which=_which_factory({"agy"}),
        skillopt_finder=lambda: None,
    )
    by_name = {it.name: it for it in items}
    assert not by_name["claude"].present
    assert not by_name["skillopt-sleep"].present
    assert backends_present(items) == 1

    report = format_preflight_report(items)
    assert "Partial" in report
    # Remediation for missing tools is surfaced, not for present ones.
    assert "npm install -g @anthropic-ai/claude-code" in report
    assert "pip install skillopt" in report


def test_no_backend_reports_nothing_to_route():
    items = check_prerequisites(
        which=_which_factory(set()),
        skillopt_finder=lambda: None,
    )
    assert backends_present(items) == 0
    report = format_preflight_report(items)
    assert "No routed backend found" in report


def test_skillopt_via_repo_counts_as_present():
    # A non-None finder result (e.g. SKILLOPT_SLEEP_REPO) counts as present even
    # when skillopt-sleep is not on PATH.
    items = check_prerequisites(
        which=_which_factory({"claude"}),
        skillopt_finder=lambda: (["python", "-m", "skillopt_sleep"], object()),
    )
    by_name = {it.name: it for it in items}
    assert by_name["skillopt-sleep"].present
