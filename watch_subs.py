"""
救乃あいす 成長分析プロジェクト — 配信中の登録者数を1分ごとに記録するスクリプト

使い方（配信中に、別のターミナルで）: uv run python watch_subs.py
出力: data/live/subs_log.csv（1回の確認ごとに1行、追記）
クォータ: 1回 1 unit。止めるときは Ctrl+C（--max-hours で自動でも止まる）
注意: 公開の登録者数は、1,000人を超えると上から3けたに丸められる
"""

import argparse
import csv
import datetime as dt
import os
import sys
import time
from pathlib import Path

import requests

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

CHANNEL = "UClHP7st0mBW9IBoXisQy4bQ"  # 救乃あいすch
URL = "https://www.googleapis.com/youtube/v3/channels"
JST = dt.timezone(dt.timedelta(hours=9))


def fetch() -> tuple[int, int] | None:
    try:
        r = requests.get(URL, params={"part": "statistics", "id": CHANNEL, "key": os.environ["YT_API_KEY"]}, timeout=30)
        s = r.json()["items"][0]["statistics"]
        return int(s["subscriberCount"]), int(s["viewCount"])
    except (requests.RequestException, ValueError, KeyError, IndexError) as e:
        print(f"  取得に失敗（{type(e).__name__}）。次の回にもう一度試します")  # APIキー入りのURLは出さない
        return None


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--interval", type=int, default=60)
    p.add_argument("--max-hours", type=float, default=6)
    p.add_argument("--out", default="data/live/subs_log.csv")
    a = p.parse_args()
    if "YT_API_KEY" not in os.environ:
        sys.exit("YT_API_KEY が見つかりません（.env を確認してください）")
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    end, first = time.monotonic() + a.max_hours * 3600, None
    print("登録者数の記録を始めます。止めるときは Ctrl+C")
    while time.monotonic() < end:
        got = fetch()
        if got:
            subs, views = got
            first = subs if first is None else first
            now = dt.datetime.now(JST)
            new = not out.exists() or out.stat().st_size == 0
            with out.open("a", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(["checked_at_jst", "subscribers", "total_views"])
                w.writerow([now.strftime("%Y-%m-%d %H:%M:%S"), subs, views])
            print(f"{now:%H:%M:%S}  登録者 {subs:,}人（記録開始から {subs - first:+}人）")
        time.sleep(a.interval)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("止めました。ここまでの記録は残っています")
