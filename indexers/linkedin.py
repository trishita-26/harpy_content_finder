import os, re, json, tempfile
from urllib.parse import quote
import requests
from datetime import datetime, timezone
from dotenv import load_dotenv

load_dotenv()
API = "https://api.linkedin.com/rest"
ORG = os.environ["LINKEDIN_ORG_ID"]                       # numeric ID of the Company Page
TOKEN = os.environ["LINKEDIN_ACCESS_TOKEN"]
VERSION = os.getenv("LINKEDIN_API_VERSION", "202511")     # YYYYMM; update if LinkedIn retires it
CACHE = "linkedin_transcripts.json"
HEADERS = {"Authorization": f"Bearer {TOKEN}", "LinkedIn-Version": VERSION,
           "X-Restli-Protocol-Version": "2.0.0"}
_whisper = None


def fetch_posts():
    posts, start, count = [], 0, 50
    while start < 500:
        r = requests.get(f"{API}/posts", headers=HEADERS, timeout=30, params={
            "author": f"urn:li:organization:{ORG}", "q": "author",
            "count": count, "start": start, "sortBy": "LAST_MODIFIED"})
        if r.status_code != 200:
            raise RuntimeError(f"LinkedIn API {r.status_code}: {r.text[:300]}")
        batch = r.json().get("elements", [])
        posts += batch
        if len(batch) < count:
            break
        start += count
    return posts


def video_download_url(video_urn):
    r = requests.get(f"{API}/videos/{quote(video_urn, safe='')}", headers=HEADERS, timeout=30)
    return r.json().get("downloadUrl") if r.status_code == 200 else None


def transcribe(url):
    global _whisper
    if _whisper is None:
        from faster_whisper import WhisperModel
        _whisper = WhisperModel("base", device="cpu", compute_type="int8")
    data = requests.get(url, timeout=180)
    data.raise_for_status()
    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as f:
        f.write(data.content)
        path = f.name
    try:
        segs, _ = _whisper.transcribe(path)
        return " ".join(s.text.strip() for s in segs).strip()
    finally:
        os.remove(path)


def run():
    from indexers.store import chunk_text, db
    cache = json.load(open(CACHE, encoding="utf-8")) if os.path.exists(CACHE) else {}
    out = []
    for p in fetch_posts():
        if p.get("lifecycleState") != "PUBLISHED":
            continue
        urn = p["id"]
        text = re.sub(r"#\w+", "", p.get("commentary") or "").strip()
        content = p.get("content") or {}
        media_id = (content.get("media") or {}).get("id", "")
        fmt, transcript = "post", None
        is_video = media_id.startswith("urn:li:video")
        if media_id.startswith("urn:li:document"):
            fmt = "document post"
        elif is_video:
            fmt = "video post"
            have = db.table("items").select("has_transcript").eq("id", f"li:{urn}").execute().data
            if urn not in cache and not (have and have[0]["has_transcript"]):
                try:
                    url = video_download_url(media_id)
                    if url:
                        cache[urn] = transcribe(url)
                        json.dump(cache, open(CACHE, "w", encoding="utf-8"))
                except Exception as e:
                    print(f"  transcript failed for {urn}: {e}")
            transcript = cache.get(urn) or None

        if text and text[-1] not in ".!?":
            text += "."
        body = " ".join(t for t in (text, transcript) if t)
        if not body:
            continue
        ms = p.get("publishedAt") or p.get("createdAt") or 0
        item = {
            "source_id": f"li:{urn}", "channel": "LinkedIn", "format": fmt,
            "title": (text.split("\n")[0] or f"LinkedIn {fmt}")[:120],
            "url": f"https://www.linkedin.com/feed/update/{urn}/",
            "published_at": datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d") if ms else None,
            "has_transcript": bool(transcript) if is_video else None,
        }
        out.append((item, chunk_text(body, 100)))
    return out


if __name__ == "__main__":
    from indexers.store import upsert_item, prune
    items = run()
    stats = {"indexed": 0, "unchanged": 0}
    for item, chunks in items:
        stats[upsert_item(item, chunks)] += 1
    prune("LinkedIn", [i["source_id"] for i, _ in items])
    print("Done:", stats)