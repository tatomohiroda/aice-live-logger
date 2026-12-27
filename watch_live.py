"""
救乃あいす 成長分析プロジェクト — 配信中の同時接続数を記録するスクリプト (v0.1)

配信中かどうかの判定:
  YouTube Data API の videos.list で、待機枠・配信の状態が分かる。
    snippet.liveBroadcastContent = "upcoming"（配信予定） / "live"（配信中） / "none"（終了・通常動画）
    liveStreamingDetails.actualStartTime … 配信が始まると入る
    liveStreamingDetails.actualEndTime   … 配信が終わると入る
    liveStreamingDetails.concurrentViewers … 配信中だけ入る「今の同接」
  → 待機枠を見つけて一定間隔で確認し、"live" の間だけ同接を記録する。終わったら自動で止まる。

使い方（配信の少し前に起動して、そのまま置いておく）:
  uv run python watch_live.py
  uv run python watch_live.py --interval 30        # 30秒ごと（既定は60秒）
  uv run python watch_live.py --video VIDEO_ID     # 枠を直接指定

出力: data/live/ccv_log.csv（1回の確認ごとに1行、追記）
クォータ: 1回の確認で 1 unit。60秒ごとに6時間でも約 400 units。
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

API = "https://www.googleapis.com/youtube/v3"
JST = dt.timezone(dt.timedelta(hours=9))
FIELDS = ["checked_at_jst", "video_id", "title", "status", "concurrent_viewers",
          "views", "likes", "comments", "actual_start", "actual_end"]


def get(endpoint: str, params: dict) -> dict:
    try:
        r = requests.get(f"{API}/{endpoint}", params={**params, "key": os.environ["YT_API_KEY"]}, timeout=30)
    except requests.RequestException as e:  # エラー文に APIキー入りのURLを出さない
        raise RuntimeError(f"{endpoint} に接続できませんでした: {type(e).__name__}") from None
    if r.status_code != 200:
        raise RuntimeError(f"{endpoint} エラー {r.status_code}: {r.text[:200]}")
    return r.json()


def self_channel(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(line for line in f if not line.startswith("#"))]
    for r in rows:
        if r.get("group") == "self":
            return r["channel_id"]
    sys.exit("channels.csv に group=self の行がありません")


def find_targets(channel_id: str) -> list[str]:
    """最新の投稿10件から、配信予定・配信中の枠を探す"""
    ch = get("channels", {"part": "contentDetails", "id": channel_id})
    uploads = ch["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
    pl = get("playlistItems", {"part": "contentDetails", "playlistId": uploads, "maxResults": 10})
    ids = [it["contentDetails"]["videoId"] for it in pl.get("items", [])]
    if not ids:
        return []
    res = get("videos", {"part": "snippet", "id": ",".join(ids)})
    return [it["id"] for it in res.get("items", [])
            if it["snippet"].get("liveBroadcastContent") in ("upcoming", "live")]


def soon_or_live(ids: list[str], minutes: int) -> list[str]:
    """配信中、または minutes 分以内に開始予定の枠だけを返す"""
    if not ids:
        return []
    res = get("videos", {"part": "snippet,liveStreamingDetails", "id": ",".join(ids)})
    now = dt.datetime.now(dt.timezone.utc)
    out = []
    for it in res.get("items", []):
        status = it["snippet"].get("liveBroadcastContent")
        sched = it.get("liveStreamingDetails", {}).get("scheduledStartTime")
        if status == "live":
            out.append(it["id"])
        elif status == "upcoming" and sched:
            t = dt.datetime.fromisoformat(sched.replace("Z", "+00:00"))
            # 予定時刻を過ぎて始まっていない枠も含む。ただし3時間を過ぎたら中止とみなす（いつまでも待たないため）
            if dt.timedelta(hours=-3) <= t - now <= dt.timedelta(minutes=minutes):
                out.append(it["id"])
    return out


def check(ids: list[str]) -> list[dict]:
    res = get("videos", {"part": "snippet,liveStreamingDetails,statistics", "id": ",".join(ids)})
    now = dt.datetime.now(JST).strftime("%Y-%m-%d %H:%M:%S")
    rows = []
    for it in res.get("items", []):
        sn, live, st = it["snippet"], it.get("liveStreamingDetails", {}), it.get("statistics", {})
        rows.append({
            "checked_at_jst": now,
            "video_id": it["id"],
            "title": sn["title"],
            "status": sn.get("liveBroadcastContent"),
            "concurrent_viewers": live.get("concurrentViewers"),
            "views": st.get("viewCount"),
            "likes": st.get("likeCount"),
            "comments": st.get("commentCount"),
            "actual_start": live.get("actualStartTime"),
            "actual_end": live.get("actualEndTime"),
        })
    return rows


def append(rows: list[dict], path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            w.writeheader()
        w.writerows(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--channels", default="channels.csv")
    ap.add_argument("--video", help="見張る枠の動画ID（省略すると自動で探す）")
    ap.add_argument("--interval", type=int, default=60, help="確認の間隔（秒）")
    ap.add_argument("--max-hours", type=float, default=8, help="この時間がたったら止める")
    ap.add_argument("--out", default="data/live/ccv_log.csv")
    ap.add_argument("--only-if-within", type=int, metavar="MIN",
                    help="GitHub用：配信中か MIN 分以内に始まる枠がなければ、何もせずに終わる")
    args = ap.parse_args()
    if "YT_API_KEY" not in os.environ:
        sys.exit("YT_API_KEY が見つかりません（.env を確認してください）")

    channel = self_channel(args.channels)
    out = Path(args.out)
    deadline = time.time() + args.max_hours * 3600
    targets = [args.video] if args.video else find_targets(channel)
    if args.only_if_within is not None:
        targets = soon_or_live(targets, args.only_if_within)
        if not targets:
            print(f"配信中、または {args.only_if_within} 分以内に始まる枠はありません。終了します")
            return
    last_search = time.time()
    seen_live = set()
    fails = 0
    print(f"見張り開始：{len(targets)} 枠  {targets}  （Ctrl+C で止める）")

    try:
        while time.time() < deadline:
            try:
                if not args.video and (not targets or time.time() - last_search > 600):  # 枠がなければ毎回、あれば10分ごとに探し直す
                    targets = sorted(set(targets) | set(find_targets(channel)))
                    last_search = time.time()
                if not targets:
                    print(f"{dt.datetime.now(JST):%H:%M:%S} 配信予定の枠がありません。待機中…")
                    time.sleep(args.interval)
                    continue
                rows = check(targets)
                fails = 0
            except (RuntimeError, ValueError, KeyError) as e:  # 一時的な失敗では止めず、次の回にもう一度試す
                fails += 1
                print(f"{dt.datetime.now(JST):%H:%M:%S} 取得に失敗（{fails}回続けて）: {e}")
                if fails >= 60:
                    sys.exit("失敗が続いたので止めます")
                time.sleep(args.interval)
                continue
            append(rows, out)
            for r in rows:
                if r["status"] == "live":
                    seen_live.add(r["video_id"])
                    print(f"{r['checked_at_jst'][11:]} 配信中  同接 {r['concurrent_viewers']}  {r['title'][:30]}")
                elif r["status"] == "upcoming":
                    print(f"{r['checked_at_jst'][11:]} 配信前  {r['title'][:30]}")

            ended = [r for r in rows if r["video_id"] in seen_live and r["actual_end"]]
            if seen_live and len(ended) == len(seen_live):
                print("配信が終わったので記録を止めます。お疲れさまでした！")
                break
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("手動で止めました")
    print(f"記録先: {out}")


if __name__ == "__main__":
    main()
