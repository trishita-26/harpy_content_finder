import os, re, json, time
import requests
from dotenv import load_dotenv
from youtube_transcript_api import YouTubeTranscriptApi
from youtube_transcript_api._errors import IpBlocked, RequestBlocked

load_dotenv()
KEY = os.environ["YOUTUBE_API_KEY"]
HANDLE = os.environ["YOUTUBE_CHANNEL_HANDLE"]
API = "https://www.googleapis.com/youtube/v3"
CACHE = "youtube_transcripts.json"
SKIP = os.getenv("SKIP_TRANSCRIPTS") == "1"


def yt(endpoint, **params):
    r = requests.get(f"{API}/{endpoint}", params={**params, "key": KEY}, timeout=20)
    r.raise_for_status()
    return r.json()


def uploads_playlist():
    ch = yt("channels", part="contentDetails", forHandle=HANDLE)["items"][0]
    return ch["contentDetails"]["relatedPlaylists"]["uploads"]


def all_video_ids(playlist):
    ids, token = [], None
    while True:
        data = yt("playlistItems", part="contentDetails", playlistId=playlist,
                  maxResults=50, **({"pageToken": token} if token else {}))
        ids += [i["contentDetails"]["videoId"] for i in data["items"]]
        token = data.get("nextPageToken")
        if not token:
            return ids


def duration_seconds(iso):
    m = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso)
    h, mi, s = (int(x or 0) for x in m.groups())
    return h * 3600 + mi * 60 + s


def get_transcript(video_id):
    """[(text, start_seconds)] in English, or None. Raises if YouTube blocks us."""
    try:
        available = list(YouTubeTranscriptApi().list(video_id))
        if not available:
            return None
        chosen = next((t for t in available if t.language_code.startswith("en")), None)
        if chosen is None:
            chosen = available[0]
            if chosen.is_translatable:
                chosen = chosen.translate("en")
        return [(s.text, int(s.start)) for s in chosen.fetch()]
    except (IpBlocked, RequestBlocked):
        raise
    except Exception as e:
        print(f"  no transcript for {video_id}: {type(e).__name__}")
        return None


def run():
    cache = json.load(open(CACHE, encoding="utf-8")) if os.path.exists(CACHE) else {}
    ids = all_video_ids(uploads_playlist())
    print(f"{len(ids)} videos on the channel")
    items, blocked = [], False
    for i in range(0, len(ids), 50):
        batch = yt("videos", part="snippet,contentDetails,status",
                   id=",".join(ids[i:i + 50]))["items"]
        for v in batch:
            if v["status"]["privacyStatus"] != "public":
                continue
            secs = duration_seconds(v["contentDetails"]["duration"])
            vid = v["id"]
            if vid in cache:
                transcript = cache[vid]
            elif SKIP or blocked:
                transcript = None              # not cached, so a later run retries it
            else:
                try:
                    transcript = get_transcript(vid)
                    cache[vid] = transcript
                    time.sleep(4)
                except (IpBlocked, RequestBlocked):
                    print("  YouTube blocked this IP. Stopping transcript fetches; rerun later.")
                    blocked, transcript = True, None
                json.dump(cache, open(CACHE, "w", encoding="utf-8"))
            items.append({
                "source_id": f"yt:{vid}", "channel": "YouTube",
                "format": "Short" if secs <= 180 else "long video",
                "title": v["snippet"]["title"],
                "url": f"https://www.youtube.com/watch?v={vid}",
                "published_at": v["snippet"]["publishedAt"][:10],
                "description": v["snippet"].get("description", ""),
                "transcript": transcript,
                "has_transcript": bool(transcript),
            })
    return items


def passages(item):
    """Title + description first, then the transcript in ~100-word timed passages."""
    out = [(f"{item['title']}. {item['description'][:1500]}".strip(), None)]
    cur, start, words = [], 0, 0
    for text, sec in (item["transcript"] or []):
        if not cur:
            start = sec
        cur.append(text)
        words += len(text.split())
        if words >= 100:
            out.append((" ".join(cur), start))
            cur, words = [], 0
    if cur:
        out.append((" ".join(cur), start))
    return out


if __name__ == "__main__":
    from indexers.store import upsert_item, prune
    items = run()
    stats = {"indexed": 0, "unchanged": 0}
    for it in items:
        stats[upsert_item(it, passages(it))] += 1
    prune("YouTube", [i["source_id"] for i in items])
    print("Done:", stats, "| with transcripts:", sum(i["has_transcript"] for i in items))