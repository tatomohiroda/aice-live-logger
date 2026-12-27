"""
GitHub Actions 用：配信を待って、同接・チャットの量・登録者数を記録する

watch_live.py が枠を見つけて終わるまで見張り、配信が始まったらチャットと登録者数の記録も始める。
ここは公開リポジトリなので、チャットは「1分ごとの件数と人数」だけを残す（1件ごとの記録は保存しない）。
出力: data/live/ccv_log.csv, chat_minutes.csv, subs_log.csv
"""

import collections
import csv
import datetime as dt
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIVE = HERE / "data" / "live"
JST = dt.timezone(dt.timedelta(hours=9))
POLL = 10


def start(script: str, *args: str) -> subprocess.Popen:
    print(f"▶ {script} を始めます", flush=True)
    return subprocess.Popen([sys.executable, "-u", str(HERE / script), *args], cwd=HERE)


def live_now() -> str | None:
    """直近3分の記録で配信中になっている動画のID"""
    log = LIVE / "ccv_log.csv"
    if not log.exists():
        return None
    now = dt.datetime.now(JST).replace(tzinfo=None)
    with log.open(encoding="utf-8-sig", newline="") as f:
        latest = {r["video_id"]: r for r in csv.DictReader(f)}
    for vid, r in latest.items():
        try:
            age = now - dt.datetime.fromisoformat(r["checked_at_jst"])
        except (TypeError, ValueError):
            continue
        if r["status"] == "live" and age < dt.timedelta(minutes=3):
            return vid
    return None


def stop(proc: subprocess.Popen | None, wait: int = 0) -> None:
    if proc is None:
        return
    try:
        proc.wait(timeout=wait)
    except subprocess.TimeoutExpired:
        proc.terminate()
        proc.wait()


def save_minutes(raw: Path) -> None:
    """1件ごとの記録を、1分ごとの件数と人数に数え直して残す"""
    if not raw.exists():
        return
    count, people = collections.Counter(), collections.defaultdict(set)
    with raw.open(encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            key = (r["published_at_jst"][:16], r["video_id"])
            count[key] += 1
            if r["role"] != "owner":
                people[key].add(r["author"])
    out = LIVE / "chat_minutes.csv"
    rows = {}
    if out.exists():
        with out.open(encoding="utf-8-sig", newline="") as f:
            rows = {(r["minute_jst"], r["video_id"]): (int(r["messages"]), int(r["viewers_chatting"])) for r in csv.DictReader(f)}
    for k in count:  # 続きの実行で同じ1分を取り直しても、二重に足さない（多いほうを残す）
        rows[k] = max(rows.get(k, (0, 0)), (count[k], len(people[k])))
    with out.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["minute_jst", "video_id", "messages", "viewers_chatting"])
        w.writerows([*k, *rows[k]] for k in sorted(rows))
    print(f"チャット {sum(count.values())}件を {len(count)}分ぶんにまとめました")


def main() -> int:
    live, chat, subs, chat_video = start("watch_live.py", *sys.argv[1:]), None, None, None
    retry_at = 0.0
    with tempfile.TemporaryDirectory() as tmp:
        while live.poll() is None:
            vid = live_now()
            if vid and subs is None:
                subs = start("watch_subs.py")
            stopped = chat is None or chat.poll() is not None
            if vid and time.monotonic() >= retry_at and (stopped or vid != chat_video):
                stop(chat)
                chat, chat_video = start("watch_chat.py", "--video", vid, "--interval", "60", "--out", tmp), vid
                retry_at = time.monotonic() + 60
            time.sleep(POLL)
        stop(chat, wait=70)     # 最後のチャットを取り終えるまで少し待つ
        stop(subs)
        save_minutes(Path(tmp) / "chat_log.csv")
    return live.returncode


if __name__ == "__main__":
    sys.exit(main())
