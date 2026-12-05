"""What gets written to each platform's scheduler (nothing is installed)."""

from __future__ import annotations

import plistlib

from llmswap.warm import schedule

PROG = ["/home/me/.local/bin/llmswap"]


def test_the_job_keeps_the_installing_shells_path_so_the_clis_are_found(monkeypatch):
    monkeypatch.setenv("PATH", "/odd/npm/bin:/usr/bin")
    plist = plistlib.loads(schedule.launchd_plist(5, PROG))
    assert plist["EnvironmentVariables"]["PATH"].startswith("/odd/npm/bin:")
    service, _ = schedule.systemd_units(5, PROG)
    assert 'Environment="PATH=/odd/npm/bin:' in service


def test_launchd_plist_runs_tick_on_an_interval():
    plist = plistlib.loads(schedule.launchd_plist(7, PROG))
    assert plist["Label"] == "com.llmswap.warmup"
    assert plist["ProgramArguments"] == [*PROG, "warm", "tick", "--quiet"]
    assert plist["StartInterval"] == 420


def test_systemd_timer_repeats_after_the_last_run():
    service, timer = schedule.systemd_units(5, ["/opt/my tools/llmswap"])
    assert 'ExecStart="/opt/my tools/llmswap" warm tick --quiet' in service
    assert "OnUnitActiveSec=5min" in timer and "WantedBy=timers.target" in timer


def test_cron_line_is_replaced_not_duplicated():
    line = schedule.cron_line(10, PROG)
    assert line.startswith("*/10 * * * * PATH=") and "'/home/me/.local/bin/llmswap' 'warm' 'tick' '--quiet'" in line
    once = schedule.merge_crontab("0 1 * * * backup\n", line)
    twice = schedule.merge_crontab(once, line)
    assert once == twice and once.count("llmswap-warm") == 1 and "backup" in once
    assert "llmswap" not in schedule.merge_crontab(twice, None)


def test_windows_task_arguments():
    args = schedule.schtasks_create_args(5, ["C:\\Users\\me\\llmswap.exe"])
    assert args[:4] == ["schtasks", "/Create", "/F", "/SC"] and "MINUTE" in args
    assert args[args.index("/MO") + 1] == "5" and args[args.index("/TN") + 1] == "llmswap-warm"


def test_cron_step_divides_the_hour_and_percent_is_escaped(monkeypatch):
    assert [schedule.cron_step(n) for n in (1, 5, 7, 8, 25, 45, 60)] == [1, 5, 6, 6, 20, 30, 60]
    line = schedule.cron_line(5, ["/opt/100%/llmswap"])
    assert "100\\%" in line and "100%/" not in line.replace("100\\%", "")


def test_environment_that_picks_the_store_is_written_into_the_job(monkeypatch):
    monkeypatch.setenv("CODEX_HOME", "/data/codex")
    monkeypatch.setenv("LLMSWAP_HOME", "/data/ls")
    plist = plistlib.loads(schedule.launchd_plist(5, PROG))["EnvironmentVariables"]
    assert plist["CODEX_HOME"] == "/data/codex" and plist["LLMSWAP_HOME"] == "/data/ls"
    service, _ = schedule.systemd_units(5, PROG)
    assert 'Environment="CODEX_HOME=/data/codex"' in service
    assert "CODEX_HOME='/data/codex'" in schedule.cron_line(5, PROG)
