#!/usr/bin/env python3
"""os-cfst async starter: start one round detached, return immediately.

Why this exists: configd (and therefore the UI/API) gives up on an
action after ~120s ("error in configd communication"), while one
cfst round takes 3-5 minutes (tcping ~200 candidates x 4 attempts
at 6 concurrency, then up to 5 x 50MB downloads). The synchronous
path left the round running detached anyway, but the UI showed an
error. So the configd action [run] no longer runs the
round themselves: they call this starter, which spawns run_cfst.py
detached (new session, output to the round's own log file
/var/db/cfst/logs/<run_id>.log, written by run_cfst.py itself)
and prints exactly one JSON object:
{"result": "started"}. The UI then polls the history
API until the new row appears. Cron is unaffected: it calls
run_cfst.py directly, not through configd.

Locking: the starter takes the same run.lock non-blocking first and
reports already_running immediately when another round is in
flight. The runner re-checks the lock on start (the real guard);
the tiny window between the starter releasing its test lock and the
runner taking it can only produce a wasted "started" that the
runner then refuses — the UI poll then simply sees no new row.
"""
import argparse
import fcntl
import json
import os
import subprocess
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = "/var/db/cfst"
LOCK_PATH = os.path.join(STATE_DIR, "run.lock")
CONFIG_PATH = "/usr/local/etc/cfst/config.json"


def out(obj):
    print(json.dumps(obj, ensure_ascii=False))
    return 0


def is_running():
    """Non-blocking flock probe on the run lock: True while a round
    holds it. The lock file not existing means no round ever ran
    (or it was cleaned up), so not running."""
    if not os.path.exists(LOCK_PATH):
        return False
    fd = os.open(LOCK_PATH, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
    return False


def main():
    ap = argparse.ArgumentParser(description="os-cfst: start one round in background")
    ap.add_argument("--status", action="store_true",
                    help="只报本轮是否在跑 (探 run.lock), 不起新进程")
    ap.add_argument("--precheck", action="store_true",
                    help="只起 COLO 预检轮 (刷新预检缓存, 不测速不写 DNS)")
    ap.add_argument("group", nargs="?", default="",
                    help="只跑指定分组 (configd 参数透传, 空 = 全部启用组)")
    args = ap.parse_args()
    only_group = (args.group or "").strip()

    if args.status:
        return out({"running": is_running()})

    # Pre-flight: refuse immediately when the plugin is disabled (or
    # the rendered config is missing/unreadable) instead of spawning
    # a runner that exits at once while the UI polls history for
    # 8 minutes waiting for a row that never comes. The runner's own
    # disabled check would only land in the round log, which the UI
    # never sees at start time; the
    # volt's run buttons already show a non-"started" result as
    # "启动失败: <error>" at once, so this is the message the user
    # actually reads.
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            _cfg = json.load(f)
    except Exception as e:
        return out({"result": "failed", "event": "config_error",
                    "error": f"读取配置失败 ({CONFIG_PATH}): {e}（先点应用生成配置）"})
    if not _cfg.get("enabled"):
        return out({"result": "failed", "event": "disabled",
                    "error": "插件未启用: 先在通用页勾选启用并点应用"})
    if only_group:
        # Same pre-flight idea: a stale group name (renamed/deleted
        # without Apply, so the rendered config still has the old
        # set) must fail at click time, not after an 8-minute poll.
        # The runner re-checks and records group_not_found itself
        # for direct CLI runs.
        _names = [str(g.get("name") or "").strip()
                  for g in (_cfg.get("groups") or [])
                  if isinstance(g, dict)]
        _names = [n for n in _names if n] or ["default"]
        if only_group not in _names:
            return out({"result": "failed", "event": "group_not_found",
                        "error": f"分组 {only_group} 不在已应用配置里"
                                 f"（现有: {', '.join(_names)}）；"
                                 f"改过分组先点「应用」"})

    os.makedirs(STATE_DIR, exist_ok=True)
    lock_fd = os.open(LOCK_PATH, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(lock_fd)
        return out({"result": "failed", "event": "already_running",
                    "error": "另一轮测速正在执行中, 本轮跳过"})
    # Test lock only; the runner takes the real lock on start.
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
    finally:
        os.close(lock_fd)

    try:
        # The runner opens its own per-round log file; the starter
        # only passes the trigger. stdout/stderr go to DEVNULL so
        # nothing leaks back into configd.
        _cmd = [sys.executable, os.path.join(BASE, "run_cfst.py"),
                "--trigger", "manual"]
        if args.precheck:
            _cmd += ["--precheck"]
        elif only_group:
            _cmd += ["--group", only_group]
        subprocess.Popen(
            _cmd,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, close_fds=True)
    except Exception as e:
        return out({"result": "error", "event": "start_failed",
                    "error": f"启动本轮失败: {e}"})
    return out({"result": "started", "event": "started",
                "group": only_group,
                "precheck": bool(args.precheck)})


if __name__ == "__main__":
    sys.exit(main())
