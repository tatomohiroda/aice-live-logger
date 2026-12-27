"""
救乃あいす 成長分析プロジェクト — 配信中のチャットの量を記録するスクリプト

記録するのは「いつ・どの種類の・誰か（匿名の記号）が書いたか」だけ。
名前とメッセージの文章は保存しない。記号は手元の乱数（state.json、Gitには上げない）で作る。

使い方（配信中に、watch_live.py とは別のターミナルで）:
  uv run python watch_chat.py
  uv run python watch_chat.py --video VIDEO_ID

出力: data/live/chat_log.csv（1メッセージ1行、追記）
クォータ: 1回 5 unit。30秒ごとで1時間 約600 unit（1日の上限は10,000）
"""

import argparse
import collections
import csv
import datetime as dt
import hashlib
import json
import os
import secrets
import sys
import time
from pathlib import Path

import requests

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

API = "https://www.googleapis.com/youtube/v3"
JST = dt.timezone(dt.timedelta(hours=9))
FIELDS = ["published_at_jst", "video_id", "type", "author", "role"]
STOP = {"liveChatEnded", "liveChatNotFound", "liveChatDisabled", "quotaExceeded", "dailyLimitExceeded"}


class ApiError(Exception):
    pass


def call(endpoint: str, params: dict) -> dict:
    try:
        r = requests.get(f"{API}/{endpoint}", params={**params, "key": os.environ["YT_API_KEY"]}, timeout=30)
        body = r.json()
    except (requests.RequestException, ValueError) as e:  # APIキー入りのURLを画面に出さない
        raise ApiError(type(e).__name__) from None
    if r.status_code != 200:
        errors = body.get("error", {}).get("errors") or [{}]
        raise ApiError(errors[0].get("reason") or f"HTTP{r.status_code}")
    return body


def find_live(ccv_log: Path) -> str | None:
    """watch_live.py の記録から、今配信中の動画IDを探す"""
    if not ccv_log.exists():
        return None
    with ccv_log.open(encoding="utf-8-sig", newline="") as f:
        live = [r for r in csv.DictReader(f) if r["status"] == "live"]
    return live[-1]["video_id"] if live else None


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--video", help="配信の動画ID（省略すると watch_live.py の記録から探す）")
    p.add_argument("--interval", type=int, default=30, help="確認の間隔（秒）")
    p.add_argument("--out", default="data/live")
    a = p.parse_args()
    if "YT_API_KEY" not in os.environ:
        sys.exit("YT_API_KEY が見つかりません（.env を確認してください）")

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    video = a.video or find_live(out / "ccv_log.csv")
    if not video:
        sys.exit("配信中の動画が見つかりません。--video で動画IDを指定してください")
    try:
        items = call("videos", {"part": "liveStreamingDetails", "id": video}).get("items", [])
    except ApiError as e:
        sys.exit(f"配信の情報を取れませんでした: {e}")
    chat = items[0].get("liveStreamingDetails", {}).get("activeLiveChatId") if items else None
    if not chat:
        sys.exit("チャットが見つかりません（配信が終わったか、チャットが無効です）")

    state_path = out / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    if "chat_salt" not in state:
        state["chat_salt"] = secrets.token_hex(16)
        state_path.write_text(json.dumps(state), encoding="utf-8")
    salt = state["chat_salt"]

    log = out / "chat_log.csv"
    seen = set()  # 途中で動かし直しても二重に書かないため
    is_new = not log.exists() or log.stat().st_size == 0
    if not is_new:
        with log.open(encoding="utf-8-sig", newline="") as f:
            seen = {(r["published_at_jst"], r["video_id"], r["author"], r["type"]) for r in csv.DictReader(f)}

    print(f"チャットの記録を始めます（{video}）。止めるときは Ctrl+C")
    token, fails, total = None, 0, 0
    per_min, people = collections.Counter(), set()
    while True:
        params = {"liveChatId": chat, "part": "id,snippet,authorDetails", "maxResults": 2000}
        if token:
            params["pageToken"] = token
        try:
            res = call("liveChat/messages", params)
            fails = 0
        except ApiError as e:
            if str(e) in STOP:
                print(f"記録を終わります（{e}）")
                break
            fails += 1
            if fails >= 10:
                print(f"10回続けて失敗したので終わります（{e}）")
                break
            if fails >= 3:
                token = None  # 続きの目印が古い場合に備えて、最近の分から取り直す
            print(f"  取得に失敗（{e}）。少し待ってもう一度試します")
            time.sleep(a.interval)
            continue

        rows = []
        for m in res.get("items", []):
            s, u = m.get("snippet", {}), m.get("authorDetails", {})
            uid = u.get("channelId") or s.get("authorChannelId")
            if not s.get("publishedAt") or not uid:
                continue
            t = dt.datetime.fromisoformat(s["publishedAt"].replace("Z", "+00:00")).astimezone(JST)
            author = hashlib.sha256((salt + uid).encode()).hexdigest()[:10]
            role = "owner" if u.get("isChatOwner") else "moderator" if u.get("isChatModerator") else "viewer"
            row = dict(zip(FIELDS, [t.strftime("%Y-%m-%d %H:%M:%S.%f"), video, s.get("type", ""), author, role]))
            key = (row["published_at_jst"], video, author, row["type"])
            if key in seen:
                continue
            seen.add(key)
            rows.append(row)
            per_min[t.strftime("%H:%M")] += 1
            people.add(author)
        if rows:
            with log.open("a", encoding="utf-8", newline="") as f:
                w = csv.DictWriter(f, FIELDS)
                if is_new:
                    w.writeheader()
                    is_new = False
                w.writerows(rows)
        total += len(rows)
        now = dt.datetime.now(JST)
        last = (now - dt.timedelta(minutes=1)).strftime("%H:%M")
        print(f"{now:%H:%M:%S}  新しく {len(rows)}件 / 合計 {total}件・{len(people)}人 / {last} の1分間 {per_min[last]}件")

        token = res.get("nextPageToken") or token
        if res.get("offlineAt"):
            print("配信が終わりました。記録を終わります")
            break
        time.sleep(max(a.interval, res.get("pollingIntervalMillis", 0) / 1000))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("止めました。ここまでの記録は残っています")
