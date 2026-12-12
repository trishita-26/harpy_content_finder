import os, re, hashlib
from dotenv import load_dotenv
from fastembed import TextEmbedding
from supabase import create_client

load_dotenv()
db = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SECRET_KEY"])
_model = TextEmbedding("BAAI/bge-small-en-v1.5")  # 384 dims, runs locally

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
    """item: dict with source_id, channel, format, title, url, published_at, has_transcript.
       chunks: list of (content, start_seconds)."""
    h = hashlib.md5((item["title"] + "".join(c for c, _ in chunks)).encode()).hexdigest()
    row = {"id": item["source_id"], "channel": item["channel"], "format": item["format"],
           "title": item["title"], "url": item["url"], "published_at": item["published_at"],
           "has_transcript": item["has_transcript"], "last_seen": "now()"}

    existing = db.table("items").select("content_hash").eq("id", row["id"]).execute().data
    if existing and existing[0]["content_hash"] == h:
        db.table("items").update({"last_seen": "now()"}).eq("id", row["id"]).execute()
        return "unchanged"

    # title is added to each passage for the vector, so passages keep their context
    vectors = embed([f"{item['title']}\n{c}" for c, _ in chunks])
    db.table("items").upsert({**row, "content_hash": h}).execute()
    db.table("chunks").delete().eq("item_id", row["id"]).execute()
    db.table("chunks").insert([
        {"item_id": row["id"], "content": c, "start_seconds": t, "embedding": v}
        for (c, t), v in zip(chunks, vectors)]).execute()
    return "indexed"

def prune(channel, seen_ids):
    """Remove items of this channel that no longer exist at the source."""
    stored = db.table("items").select("id").eq("channel", channel).execute().data
    gone = [r["id"] for r in stored if r["id"] not in set(seen_ids)]
    for gid in gone:
        db.table("items").delete().eq("id", gid).execute()
    print(f"  pruned {len(gone)} removed {channel} items")