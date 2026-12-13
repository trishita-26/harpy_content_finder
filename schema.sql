-- Harpy content finder: run this once in the Supabase SQL Editor.

create extension if not exists vector;

-- one row per piece of content (article, Short, Reel, post...)
create table if not exists items (
  id text primary key,
  channel text not null,
  format text not null,
  title text,
  url text,
  published_at date,
  has_transcript boolean,
  content_hash text,
  last_seen timestamptz default now()
);

-- each piece is split into small passages so we can show "the sentence that matched"
create table if not exists chunks (
  id bigserial primary key,
  item_id text references items(id) on delete cascade,
  content text not null,
  start_seconds int,                 -- video timestamp, null for text
  embedding vector(384),
  fts tsvector generated always as (to_tsvector('english', content)) stored
);

create index if not exists chunks_embedding_idx on chunks using hnsw (embedding vector_cosine_ops);
create index if not exists chunks_fts_idx on chunks using gin (fts);
create index if not exists chunks_item_idx on chunks (item_id);
create index if not exists items_channel_idx on items (channel);

-- hybrid search: meaning (vector) + exact words (keyword), one channel at a time
create or replace function search_chunks(
  query_embedding vector(384), query_text text,
  match_count int default 40, filter_channel text default null)
returns table (chunk_id bigint, item_id text, content text,
               start_seconds int, similarity float, keyword_rank float)
language sql stable as $$
  with pool as materialized (
    select c.id, c.item_id, c.content, c.start_seconds, c.embedding, c.fts
    from chunks c join items i on i.id = c.item_id
    where filter_channel is null or i.channel = filter_channel
  ),
  sem as (
    select p.id, 1 - (p.embedding <=> query_embedding) as similarity
    from pool p
    order by p.embedding <=> query_embedding
    limit match_count
  ),
  kw as (
    select p.id, ts_rank(p.fts, websearch_to_tsquery('english', query_text))::float as keyword_rank
    from pool p
    where p.fts @@ websearch_to_tsquery('english', query_text)
    order by keyword_rank desc
    limit match_count
  ),
  ids as (select id from sem union select id from kw)
  select p.id, p.item_id, p.content, p.start_seconds,
         coalesce(sem.similarity, 1 - (p.embedding <=> query_embedding))::float,
         coalesce(kw.keyword_rank, 0)::float
  from ids
  join pool p on p.id = ids.id
  left join sem on sem.id = p.id
  left join kw on kw.id = p.id;
$$;

-- newer Supabase projects do not give the API role access to tables you create yourself
grant all on table public.items to service_role;
grant all on table public.chunks to service_role;
grant usage, select on all sequences in schema public to service_role;
grant execute on function public.search_chunks(vector, text, int, text) to service_role;
