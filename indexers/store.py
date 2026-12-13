import os, re, hashlib
from dotenv import load_dotenv
from fastembed import TextEmbedding
from supabase import create_client

load_dotenv()
db = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SECRET_KEY"])
_model = TextEmbedding("BAAI/bge-small-en-v1.5", threads=1)

def embed(texts, task="document"):
    """task='document' for indexing, 'query' for search terms."""
    fn = _model.query_embed if task == "query" else _model.embed
    return [v.tolist() for v in fn(texts, batch_size=32)]

def chunk_text(text, target_words=120):
    """Group sentences into ~120-word passages. Returns [(content, None)]."""
    sentences = re.split(r"(?<=[.!?])\s+", text)
    chunks, cur = [], []
    for s in sentences:
        cur.append(s)
        if len(" ".join(cur).split()) >= target_words:
            chunks.append((" ".join(cur), None))
            cur = []
    if cur:
        chunks.append((" ".join(cur), None))
    return chunks

def upsert_item(item, chunks):
    h = hashlib.md5((item["title"] + "".join(c for c, _ in chunks)).encode()).hexdigest()
    row = {"id": item["source_id"], "channel": item["channel"], "format": item["format"],
           "title": item["title"], "url": item["url"], "published_at": item["published_at"],
           "has_transcript": item["has_transcript"], "last_seen": "now()"}

    existing = db.table("items").select("content_hash,has_transcript").eq("id", row["id"]).execute().data
    if existing and existing[0]["content_hash"] == h:
        db.table("items").update({"last_seen": "now()"}).eq("id", row["id"]).execute()
        return "unchanged"
    # this run couldn't get a transcript but we already stored one: keep it
    if existing and existing[0]["content_hash"] == h:
        db.table("items").update({**{k: row[k] for k in ("format", "title", "url", "published_at")},
                                  "last_seen": "now()"}).eq("id", row["id"]).execute()
        return "unchanged"

    vectors = embed([f"{item['title']}\n{c}" for c, _ in chunks])
    db.table("items").upsert({**row, "content_hash": h}).execute()
    db.table("chunks").delete().eq("item_id", row["id"]).execute()
    db.table("chunks").insert([
        {"item_id": row["id"], "content": c, "start_seconds": t, "embedding": v}
        for (c, t), v in zip(chunks, vectors)]).execute()
    return "indexed"

def prune(channel, seen_ids):
    """Remove items that no longer exist at the source."""
    stored = [r["id"] for r in db.table("items").select("id").eq("channel", channel).execute().data]
    if not seen_ids or (stored and len(seen_ids) < 0.8 * len(stored)):
        print(f"  prune skipped for {channel}: only {len(seen_ids)} of {len(stored)} found (fetch problem?)")
        return
    seen = set(seen_ids)
    gone = [i for i in stored if i not in seen]
    for gid in gone:
        db.table("items").delete().eq("id", gid).execute()
    print(f"  pruned {len(gone)} removed {channel} items")

import time as _time

def _retry(fn):
    def wrapper(*args, **kwargs):
        for attempt in range(5):
            try:
                return fn(*args, **kwargs)
            except Exception as e:
                if attempt == 4:
                    raise
                wait = 2 ** attempt
                print(f"  db error ({type(e).__name__}), retrying in {wait}s")
                _time.sleep(wait)
    return wrapper

upsert_item = _retry(upsert_item)
prune = _retry(prune)