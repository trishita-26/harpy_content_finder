# Harpy Content Finder

A Slack slash command, `/content <search term>`, that searches everything Harpy Media has published
(website, YouTube Shorts and videos, Instagram, LinkedIn) and returns the best matches, ranked by how well
they answer the term, with links and a ready-to-send block for an email or WhatsApp reply.

```
/content stranded inventory
```

Each result shows the title, channel, format, publish date, link and the sentence that matched.
For videos the link opens at the matched moment. If nothing is relevant enough, the reply says
Harpy has no content on the term.

## How it works

1. **Indexers** (`indexers/`) pull content from each channel using official APIs (the website is read from its public sitemap)
   and split it into short passages.
2. Each passage is turned into a vector by a small local model (`bge-small-en-v1.5`) and stored in **Supabase** (Postgres + pgvector).
3. A search runs **per channel**, combining meaning (vector) and exact words (keyword), then a local
   **reranker** reads the search term together with each passage and scores how well it answers it.
4. Anything under the relevance cutoff (`MIN_RERANK`, default 1.5) is dropped. If nothing passes, the reply is "no content".
5. A **GitHub Actions** job re-runs the indexers every night, so new content is picked up and deleted content drops out.

No paid APIs are used. Models run on the CPU of the server and of the indexing job.

## Setup (about 15 minutes)

You need accounts on GitHub, Supabase, Slack and Render (all free tiers), and Python 3.11.

### 1. Get the code
```bash
git clone https://github.com/trishita-26/harpy_content_finder.git
cd harpy_content_finder
python -m venv venv
source venv/bin/activate          # Windows PowerShell: venv\Scripts\Activate.ps1
pip install -r requirements-index.txt
cp .env.example .env              # then fill it in as you go (see Configuration)
```

### 2. Database (Supabase)
1. Create a project (free plan). Pick the region closest to your team.
2. Open **SQL Editor**, paste the whole of [`schema.sql`](schema.sql) and run it.
3. **Project Settings > API**: copy the project URL and the **secret** key into `.env`
   as `SUPABASE_URL` and `SUPABASE_SECRET_KEY` (the older name for this key is `service_role`).

### 3. Slack app
1. Go to https://api.slack.com/apps > **Create New App > From scratch**.
2. **Basic Information**: copy the **Signing Secret** into `.env` as `SLACK_SIGNING_SECRET`.
3. **Slash Commands > Create New Command**: command `/content`, usage hint `[search term]`.
   Leave the Request URL as a placeholder for now; you set it in step 5.
4. Make sure **Socket Mode is off**. **Install App** to your workspace.

### 4. API keys for the content sources
| Source | What you need | Where |
|---|---|---|
| Website | nothing (public sitemap) | |
| YouTube | `YOUTUBE_API_KEY`, `YOUTUBE_CHANNEL_HANDLE` (for example `@ranktop3onamazon`) | Google Cloud Console > enable **YouTube Data API v3** > Credentials > API key (restrict it to that API) |
| Instagram | `INSTAGRAM_ACCOUNT_ID`, `INSTAGRAM_ACCESS_TOKEN` | see [Instagram token](#instagram-token) |
| LinkedIn | `LINKEDIN_ORG_ID`, `LINKEDIN_ACCESS_TOKEN` | see [LinkedIn](#linkedin) |

### 5. Run the first index
```bash
python -m indexers.website      # ~1,100 pages, 10-20 minutes the first time
SKIP_TRANSCRIPTS=1 python -m indexers.youtube
python -m indexers.instagram
python -m indexers.linkedin     # only once you have LinkedIn access
```
(Windows PowerShell: `$env:SKIP_TRANSCRIPTS="1"` on its own line before the YouTube command.)
Test locally without Slack:
```bash
python search.py stranded inventory
```

### 6. Deploy the Slack endpoint (Render)
1. **New > Web Service**, connect this repo. Instance type **Free**.
2. **Build command**
   ```
   pip install -r requirements.txt && python -c "from fastembed import TextEmbedding; from fastembed.rerank.cross_encoder import TextCrossEncoder; TextEmbedding('BAAI/bge-small-en-v1.5'); TextCrossEncoder('Xenova/ms-marco-MiniLM-L-6-v2')"
   ```
3. **Start command**: `uvicorn app:app --host 0.0.0.0 --port $PORT`
4. **Environment variables**: `SUPABASE_URL`, `SUPABASE_SECRET_KEY`, `SLACK_SIGNING_SECRET`, `MIN_RERANK=1.5`,
   `PYTHON_VERSION=3.11.9`, `FASTEMBED_CACHE_PATH=/opt/render/project/src/.fastembed_cache`
5. When it is live, check `https://<your-service>.onrender.com/health` returns `{"ok":true}`.
6. In Slack, edit the `/content` command and set the Request URL to
   `https://<your-service>.onrender.com/slack/content`. Save.
7. Free Render services sleep after 15 minutes idle, and waking takes longer than Slack's 3-second limit.
   Add a free monitor (for example UptimeRobot, HTTP check every 5 minutes) on the `/health` URL.

### 7. Nightly refresh (GitHub Actions)
In the repo: **Settings > Secrets and variables > Actions**, add these secrets:
`SUPABASE_URL`, `SUPABASE_SECRET_KEY`, `YOUTUBE_API_KEY`, `YOUTUBE_CHANNEL_HANDLE`,
`INSTAGRAM_ACCOUNT_ID`, `INSTAGRAM_ACCESS_TOKEN` (and the two LinkedIn ones once available).
`.github/workflows/refresh.yml` then runs every night at 02:00 IST. Run it once by hand from the
**Actions** tab to check it works.

## Configuration

Everything that changes between accounts is an environment variable. **Moving the tool to Harpy's real
Instagram and LinkedIn accounts means changing these values only. No code changes.**

| Variable | Used by | Purpose |
|---|---|---|
| `SUPABASE_URL`, `SUPABASE_SECRET_KEY` | all | database |
| `SLACK_SIGNING_SECRET` | server | verifies requests really come from Slack |
| `YOUTUBE_API_KEY`, `YOUTUBE_CHANNEL_HANDLE` | YouTube indexer | which channel to read |
| `INSTAGRAM_ACCOUNT_ID`, `INSTAGRAM_ACCESS_TOKEN` | Instagram indexer | which account to read |
| `LINKEDIN_ORG_ID`, `LINKEDIN_ACCESS_TOKEN`, `LINKEDIN_API_VERSION` | LinkedIn indexer | which Company Page to read |
| `MIN_RERANK` | server | relevance cutoff (higher = stricter) |
| `SKIP_TRANSCRIPTS` | YouTube indexer | set to `1` to skip transcript fetching |

Tokens and keys live only in `.env` (git-ignored), Render and GitHub secrets. Never commit them.

## Instagram token

The Instagram API needs a professional account linked to a Facebook Page, and a Meta developer app
(use case with the **API setup with Facebook login**; permissions `instagram_basic`, `pages_show_list`,
`pages_read_engagement`, `business_management`).

1. In **Graph API Explorer**, pick your app, generate a user token with those permissions.
2. Put the short-lived token in `.env` as `INSTAGRAM_ACCESS_TOKEN`, and add `META_APP_ID` and `META_APP_SECRET`
   (App settings > Basic).
3. Run `python make_token.py`. It exchanges the token for a **Page token that does not expire**
   (it prints `expires_at: 0`). Put that value back in `.env` and in the GitHub secret.
4. Get the account id with `me/accounts?fields=name,instagram_business_account` in the Explorer.

The Page token stops working if the Facebook user changes their password or removes the app; repeat the steps then.

## LinkedIn

`indexers/linkedin.py` reads Company Page posts through LinkedIn's official Posts API, which needs the
**Community Management API** product (LinkedIn approves it manually). It is built from LinkedIn's
documentation and **has not been tested against a live account**, because approval had not arrived when
this was submitted. Expect small fixes on first contact with a real token. If LinkedIn rejects the API version,
set `LINKEDIN_API_VERSION` (format `YYYYMM`).

## Files

| Path | What it does |
|---|---|
| `app.py` | Slack endpoint (`/slack/content`) and the `/health` check |
| `search.py` | hybrid search, reranking, relevance cutoff (`python search.py <term>` to try it) |
| `indexers/website.py` | reads the sitemap, extracts page text |
| `indexers/youtube.py` | YouTube Data API for titles and descriptions, transcripts where available |
| `indexers/instagram.py` | Instagram Graph API; Reels are transcribed locally with Whisper |
| `indexers/linkedin.py` | LinkedIn Posts API (see above) |
| `indexers/store.py` | chunking, embedding, saving, removing deleted items |
| `run_tests.py` | runs the 10 test terms and saves `test_results.csv` |
| `export_index.py` | exports the index as `index.csv` |
| `schema.sql` | database tables and search function |
| `.github/workflows/refresh.yml` | nightly refresh |

## Known limits

- **YouTube transcripts** come from an unofficial library, because the official API only allows caption
  downloads for videos you own. YouTube often blocks cloud server addresses, so the nightly job runs
  with `SKIP_TRANSCRIPTS=1` (titles and descriptions only) and keeps transcripts already stored. Run
  `python -m indexers.youtube` from a normal machine now and then to add transcripts for new videos.
- **Instagram and LinkedIn videos** are transcribed with a small local Whisper model, so transcripts are machine-made and can contain errors.
  Instagram has no timestamped video links, so Reels link to the post.
- **Search is sensitive to wording.** The relevance cutoff favours returning nothing over returning weak matches,
  so an unusual phrasing of a real topic can occasionally get no result.
- **Free tiers:** Render's 512 MB free instance is tight for the two models; Supabase free projects pause after a week with no activity (the nightly job keeps it active).
