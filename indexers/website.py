import json, re, time
import requests
from bs4 import BeautifulSoup
from concurrent.futures import ThreadPoolExecutor

BASE = "https://goharpy.com"
HEADERS = {"User-Agent": "HarpyContentFinder/1.0 (internal search tool)"}
SKIP = ("/book", "/contact", "/privacy", "/terms", "/careers",
        "/socials", "/newsletter", "/img/", ".pdf", ".jpg", ".png")

HUB_PAGES = {f"{BASE}/{s}" for s in ("blog", "articles", "news", "guides", "glossary",
             "case-studies", "intel", "frameworks", "services", "socials", "newsletter",
             "about", "founder", "logo-folio")}
def is_hub(url):
    u = url.rstrip("/")
    return u in HUB_PAGES or re.fullmatch(rf"{BASE}/glossary/[a-z0-9]", u) is not None

FORMAT_BY_SECTION = {
    "case-studies": "case study", "guides": "guide", "glossary": "glossary",
    "blog": "article", "articles": "article", "news": "news",
    "intel": "article", "frameworks": "guide","guide": "guide",
}

def get_sitemap_urls(url=f"{BASE}/sitemap.xml"):
    soup = BeautifulSoup(requests.get(url, headers=HEADERS, timeout=20).text, "xml")
    if soup.find("sitemapindex"):  # sitemap of sitemaps
        urls = []
        for loc in soup.select("sitemap > loc"):
            urls += get_sitemap_urls(loc.text.strip())
        return urls
    return [(u.loc.text.strip(), u.lastmod.text.strip() if u.lastmod else None)
            for u in soup.find_all("url")]

def find_date(soup, lastmod):
    meta = soup.find("meta", property="article:published_time")
    if meta and meta.get("content"):
        return meta["content"][:10]
    for s in soup.find_all("script", type="application/ld+json"):
        m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', s.string or "")
        if m:
            return m.group(1)[:10]
    t = soup.find("time", datetime=True)
    if t:
        return t["datetime"][:10]
    return lastmod[:10] if lastmod else None

def scrape(item):
    url, lastmod = item
    try:
        r = None
        for _ in range(3):
            try:
                r = requests.get(url, headers=HEADERS, timeout=20)
                break
            except requests.RequestException:
                time.sleep(2)
        if r is None:
            return None
        if r.status_code != 200:
            return None
        soup = BeautifulSoup(r.text, "lxml")
        title_tag = soup.find("meta", property="og:title") or soup.find("h1")
        title = title_tag.get("content") if title_tag and title_tag.name == "meta" else (title_tag.get_text(strip=True) if title_tag else url)
        def extract(drop):
            s = BeautifulSoup(r.text, "lxml")
            for tag in s(drop):
                tag.decompose()
            cands = [s.find("article"), s.find("main"), s.body]
            return max((re.sub(r"\s+", " ", c.get_text(" ", strip=True)) for c in cands if c),
                       key=len, default="")

        text = extract(["script", "style", "nav", "header", "footer", "form", "noscript"])
        if len(text) < 300:          # content was probably inside <header>/<form>: keep them
            text = extract(["script", "style", "noscript"])
        for marker in ("Ready to Scale", "Harpy Intel, in your inbox."):
            text = text.split(marker)[0]
        text = text.replace("Book Free Consultation", "").strip()
        section = url.replace(BASE, "").strip("/").split("/")[0]
        return {
            "source_id": url, "channel": "Website",
            "format": FORMAT_BY_SECTION.get(section, "page"),
            "title": title.replace(" — Harpy Media", "").strip(),
            "url": url, "published_at": find_date(soup, lastmod),
            "text": text, "has_transcript": None,
        }
    except Exception as e:
        print("FAILED", url, e)
        return None

def run():
    items = [(u, m) for u, m in get_sitemap_urls()
            if not any(s in u for s in SKIP) and not is_hub(u)]
    print(f"{len(items)} URLs to scrape")
    with ThreadPoolExecutor(max_workers=5) as pool:
        pages = [p for p in pool.map(scrape, items) if p and len(p["text"]) > 200]
    print(f"{len(pages)} pages with real content")
    return pages

if __name__ == "__main__":
    from indexers.store import upsert_item, chunk_text, prune
    pages = run()
    stats = {"indexed": 0, "unchanged": 0}
    for i, p in enumerate(pages, 1):
        stats[upsert_item(p, chunk_text(p["text"]))] += 1
        if i % 50 == 0:
            print(f"{i}/{len(pages)} {stats}")
    prune("Website", [p["source_id"] for p in pages])
    print("Done:", stats)