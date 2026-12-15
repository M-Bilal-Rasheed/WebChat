"""
Integration tests for the PostgreSQL data layer (app/database/postgres.py).

They run against a real PostgreSQL server:
  * TEST_DATABASE_URL, if set (use a throwaway database: tables are truncated), else
  * an embedded server from the optional `pgserver` package, else the module is skipped.
"""
import os
import uuid
from datetime import datetime, timedelta

import pytest
import pytest_asyncio

from app.database.postgres import Database

TABLES = (
    "handoff_messages, handoff_sessions, qa_pairs, "
    "conversation_notes, messages, conversations, documents, crawl_jobs, pages, "
    "long_term_memory, platform_settings, ai_usage, sites, users"
)


def _database_url():
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        return url
    try:
        import pgserver
    except ImportError:
        pytest.skip("Set TEST_DATABASE_URL or install pgserver to run PostgreSQL tests")
    data_dir = os.path.join(os.path.dirname(__file__), ".pgdata")
    return pgserver.get_server(data_dir, cleanup_mode=None).get_uri()


@pytest_asyncio.fixture
async def db():
    database = Database(_database_url())
    await database.connect()
    await database.pool.execute(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE")
    yield database
    await database.disconnect()


@pytest_asyncio.fixture
async def owner(db):
    user_id = await db.create_user({
        "email": "Owner@Example.com", "name": "Site Owner", "password_hash": "x", "role": "user",
    })
    return await db.get_user_by_id(user_id)


@pytest_asyncio.fixture
async def site(db, owner):
    await db.create_site({
        "site_id": "kestrel", "url": "https://kestrelphysio.co.uk", "name": "Kestrel Physio",
        "user_id": owner["_id"], "status": "ready", "config": {"appearance": {"chat_title": "Hi"}},
    })
    return await db.get_site("kestrel")


# ------------------------------------------------------------------ users

@pytest.mark.asyncio
async def test_users_lookup_is_case_insensitive_and_ids_match(db, owner):
    found = await db.get_user_by_email("owner@example.com")
    assert found["_id"] == owner["_id"] == found["user_id"]
    assert await db.get_user_by_id("not-a-uuid") is None


@pytest.mark.asyncio
async def test_duplicate_email_is_rejected(db, owner):
    with pytest.raises(Exception):
        await db.create_user({"email": "OWNER@example.com", "name": "Dup", "password_hash": "x"})


@pytest.mark.asyncio
async def test_agents_belong_to_owner_and_transfer(db, owner):
    agent_id = await db.create_user({
        "email": "agent@example.com", "name": "Agent", "password_hash": "x", "role": "agent",
        "owner_id": owner["_id"], "assigned_site_ids": ["kestrel"],
    })
    agents = await db.list_users_agents_for_owner(owner["_id"])
    assert [a["_id"] for a in agents] == [agent_id]
    assert agents[0]["assigned_site_ids"] == ["kestrel"]

    admin_id = await db.create_user({"email": "admin@example.com", "name": "Admin", "password_hash": "x", "role": "admin"})
    assert await db.transfer_agents_to_user(owner["_id"], admin_id) == 1
    assert (await db.get_user_by_id(agent_id))["owner_id"] == admin_id


# ------------------------------------------------------------ sites

@pytest.mark.asyncio
async def test_site_config_round_trips_and_optional_settings_are_absent(db, site, owner):
    assert site["config"]["appearance"]["chat_title"] == "Hi"
    assert "handoff_config" not in site and "crawl_schedule" not in site
    assert [s["site_id"] for s in await db.list_sites(owner["_id"])] == ["kestrel"]
    await db.update_site("kestrel", {"config": {"behavior": {"temperature": 0.2}}})
    assert (await db.get_site("kestrel"))["config"] == {"behavior": {"temperature": 0.2}}


@pytest.mark.asyncio
async def test_deleting_a_site_cascades_to_its_data(db, site):
    await db.save_message("s1", "user", "Hello there", site_id="kestrel")
    await db.create_qa_pair({"site_id": "kestrel", "question": "Q?", "answer": "A"})
    assert await db.delete_site("kestrel")
    for table in ("conversations", "messages", "qa_pairs"):
        assert await db.pool.fetchval(f"SELECT count(*) FROM {table}") == 0


@pytest.mark.asyncio
async def test_crawl_schedule_update_merges_instead_of_replacing(db, site):
    await db.update_crawl_schedule("kestrel", {"enabled": True, "frequency": "daily"})
    await db.update_crawl_schedule("kestrel", {"next_crawl_at": datetime(2026, 11, 12, 9, 0)})
    schedule = await db.get_crawl_schedule("kestrel")
    assert schedule["enabled"] is True and schedule["frequency"] == "daily"
    assert schedule["next_crawl_at"] == datetime(2026, 11, 12, 9, 0)
    assert [s["site_id"] for s in await db.get_sites_with_schedules()] == ["kestrel"]


# ---------------------------------------------------- conversations

@pytest.mark.asyncio
async def test_messages_keep_order_and_history_window(db, site):
    for i in range(5):
        await db.save_message("s1", "user" if i % 2 == 0 else "assistant", f"message {i}", site_id="kestrel")
    history = await db.get_conversation_history("s1", limit=3)
    assert [m["content"] for m in history] == ["message 2", "message 3", "message 4"]
    full = await db.get_conversation_full("s1")
    assert full["stats"]["message_count"] == 5
    assert full["first_response_at"] is not None


@pytest.mark.asyncio
async def test_unknown_site_does_not_break_saving(db):
    await db.save_message("orphan", "user", "Hi", site_id="does-not-exist")
    conv = await db.get_conversation_full("orphan")
    assert conv["site_id"] is None


@pytest.mark.asyncio
async def test_feedback_by_index_and_qa_marker(db, site):
    await db.save_message("s1", "user", "Is parking free?", site_id="kestrel")
    await db.save_message("s1", "assistant", "Yes, two hours", site_id="kestrel", sources=[{"url": "https://k/p", "title": "Parking"}])
    assert await db.add_feedback_by_index("s1", 1, "positive")
    assert await db.mark_message_has_qa("s1", 1, "qa-1")
    message = await db.get_message_by_index("s1", 1)
    assert message["feedback"] == "positive" and message["qa_pair_id"] == "qa-1"
    assert message["sources"][0]["title"] == "Parking"


@pytest.mark.asyncio
async def test_paginated_list_filters_and_counts(db, site):
    await db.save_message("a", "user", "First question", site_id="kestrel")
    await db.save_message("a", "assistant", "Answer", site_id="kestrel")
    await db.save_message("b", "user", "Other question", site_id="kestrel")
    await db.update_conversation_tags("b", ["billing"])
    rows, total = await db.get_conversations_paginated(site_id="kestrel")
    assert total == 2
    by_id = {r["session_id"]: r for r in rows}
    assert by_id["a"]["message_count"] == 2 and by_id["a"]["first_message"] == "First question"
    rows, total = await db.get_conversations_paginated(site_ids=["kestrel"], tag="billing")
    assert total == 1 and rows[0]["session_id"] == "b"


@pytest.mark.asyncio
async def test_search_finds_words_and_returns_snippet(db, site):
    await db.save_message("a", "user", "Do you accept insurance from Bupa?", site_id="kestrel")
    await db.save_message("b", "user", "Where do I park?", site_id="kestrel")
    rows, total = await db.search_conversations("insurance", site_id="kestrel")
    assert total == 1 and rows[0]["session_id"] == "a"
    assert "insurance" in rows[0]["matching_snippet"]


@pytest.mark.asyncio
async def test_notes_status_and_auto_close(db, site):
    await db.save_message("s1", "user", "Hello", site_id="kestrel")
    note = await db.add_conversation_note("s1", "Called back")
    assert await db.update_conversation_note("s1", note["note_id"], "Called back twice")
    assert (await db.get_conversation_full("s1"))["notes"][0]["content"] == "Called back twice"
    assert await db.delete_conversation_note("s1", note["note_id"])
    assert await db.update_conversation_status("s1", "resolved")
    assert (await db.get_conversation_full("s1"))["resolved_at"] is not None

    await db.save_message("old", "user", "Hello", site_id="kestrel")
    await db.pool.execute("UPDATE conversations SET updated_at = $1 WHERE session_id = 'old'", datetime.utcnow() - timedelta(days=30))
    assert await db.auto_close_inactive_conversations(7) == 1


# ------------------------------------------------------------ handoff

@pytest.mark.asyncio
async def test_handoff_queue_visibility_and_counts(db, site):
    h1 = await db.create_handoff_session("s1", "kestrel", visitor_name="Claire")
    h2 = await db.create_handoff_session("s2", "kestrel")
    await db.update_handoff_status(h2["handoff_id"], "active", agent_id="agent-b", agent_name="Dan")
    await db.add_handoff_message(h1["handoff_id"], "visitor", "Still there?")

    rows, total, pending, active = await db.get_handoff_queue(site_id="kestrel")
    assert (total, pending, active) == (2, 1, 1)
    assert rows[0]["handoff_id"] == h1["handoff_id"]  # pending first
    assert rows[0]["message_count"] == 1 and rows[0]["last_message_preview"] == "Still there?"

    rows, total, _, _ = await db.get_handoff_queue(site_id="kestrel", agent_queue_user_id="agent-a")
    assert [r["handoff_id"] for r in rows] == [h1["handoff_id"]]  # agent-a cannot see agent-b's chat


@pytest.mark.asyncio
async def test_handoff_messages_since_and_requeue_signal(db, site):
    h = await db.create_handoff_session("s1", "kestrel")
    first = await db.add_handoff_message(h["handoff_id"], "visitor", "one")
    await db.add_handoff_message(h["handoff_id"], "agent", "two", sender_name="Amira")
    result = await db.get_handoff_messages(h["handoff_id"], since=first["timestamp"])
    assert [m["content"] for m in result["messages"]] == ["two"]
    await db.bump_handoff_visitor_requeue_pending(h["handoff_id"])
    assert (await db.get_handoff_session(h["handoff_id"]))["visitor_queue_signals"] == 1
    assert await db.add_handoff_message("missing", "visitor", "x") is None


# ------------------------------------------------- Q&A

@pytest.mark.asyncio
async def test_qa_pairs_stats_and_rag_list(db, site):
    qa = await db.create_qa_pair({"site_id": "kestrel", "question": "Do you open Sundays?", "answer": "No"})
    await db.create_qa_pair({"site_id": "kestrel", "question": "Old", "answer": "x", "enabled": False})
    await db.increment_qa_use_count(qa["id"])
    stats = await db.get_qa_stats("kestrel")
    assert (stats["total_pairs"], stats["enabled_pairs"], stats["total_uses"]) == (2, 1, 1)
    assert [q["id"] for q in await db.get_qa_for_rag("kestrel")] == [qa["id"]]
    updated = await db.update_qa_pair(qa["id"], {"answer": "Closed on Sundays"})
    assert updated["answer"] == "Closed on Sundays"


# ----------------------------------------------------- jobs, analytics

@pytest.mark.asyncio
async def test_crawl_job_lifecycle_sets_completed_at(db, site):
    job_id = await db.create_scheduled_crawl_job("kestrel", site["url"], trigger="scheduled")
    assert (await db.get_running_crawl_job("kestrel"))["_id"] == job_id
    await db.update_crawl_job(job_id, error="timeout on /about")
    await db.update_crawl_job(job_id, status="completed", pages_crawled=12, pages_indexed=11)
    history = await db.get_crawl_history("kestrel")
    assert history[0]["status"] == "completed" and history[0]["errors"] == ["timeout on /about"]
    assert history[0]["completed_at"] is not None
    assert await db.get_running_crawl_job("kestrel") is None


@pytest.mark.asyncio
async def test_analytics_numbers_agree_across_endpoints(db, site):
    await db.save_message("a", "user", "How much is a massage?", site_id="kestrel")
    await db.save_message("a", "assistant", "£55", site_id="kestrel", sources=[{"url": "https://k/prices", "title": "Prices"}])
    await db.save_message("b", "user", "How much is a massage?", site_id="kestrel")
    await db.add_feedback_by_index("a", 1, "positive")
    await db.create_handoff_session("b", "kestrel")

    overview = await db.analytics_overview(["kestrel"])
    assert overview["total_conversations"] == 2 and overview["total_messages"] == 3
    assert overview["positive_feedback"] == 1 and overview["total_handoffs"] == 1

    now = datetime.utcnow()
    trend = await db.conversation_trend(["kestrel"], now - timedelta(days=1), now + timedelta(minutes=1), now - timedelta(days=2))
    assert trend["current_conversations"] == overview["total_conversations"]
    assert trend["current_messages"] == overview["total_messages"]

    by_site = await db.conversations_by_site()
    assert by_site[0]["conversation_count"] == 2 and by_site[0]["message_count"] == 3

    questions, total_q = await db.popular_questions(["kestrel"], 5)
    assert questions[0]["count"] == 2 and total_q == 2
    sources, total_s = await db.sources_used(["kestrel"], 5)
    assert sources[0]["title"] == "Prices" and total_s == 1
    recent = await db.recent_conversations(["kestrel"], 5)
    assert {r["session_id"] for r in recent} == {"a", "b"}


@pytest.mark.asyncio
async def test_whitelabel_and_memory_merge(db):
    await db.update_platform_whitelabel({"platform_name": "WebChat"})
    await db.update_platform_whitelabel({"primary_color": "#1E6B52"})
    config = await db.get_platform_whitelabel()
    assert config["platform_name"] == "WebChat" and config["primary_color"] == "#1E6B52"

    await db.save_user_memory("u1", "tone", "short")
    await db.save_user_memory("u1", "lang", "en")
    assert await db.get_user_memory("u1") == {"tone": "short", "lang": "en"}


@pytest.mark.asyncio
async def test_analytics_scope_hides_other_sites(db, site, owner):
    """A site owner's analytics count only their own sites."""
    await db.create_site({"site_id": "other", "url": "https://other.com", "name": "Other", "user_id": owner["_id"]})
    await db.save_message("a", "user", "Hello from kestrel", site_id="kestrel")
    await db.save_message("b", "user", "Hello from other", site_id="other")
    assert (await db.analytics_overview(["kestrel"]))["total_conversations"] == 1
    assert (await db.analytics_overview(None))["total_conversations"] == 2
    assert (await db.analytics_overview([]))["total_conversations"] == 0
    assert [r["site_id"] for r in await db.conversations_by_site(["other"])] == ["other"]


# ------------------------------------------------- shared database safety

@pytest.mark.asyncio
async def test_works_next_to_another_apps_tables():
    """Bug: on a Neon database shared with another app, startup failed with
    'column "role" does not exist' because public.users already existed.
    WebChat now keeps its tables in their own schema and never touches public ones."""
    import asyncpg
    from unittest.mock import patch
    from app.database.postgres import _clean_dsn

    url = _database_url()
    raw = await asyncpg.connect(_clean_dsn(url))
    try:
        await raw.execute("DROP SCHEMA IF EXISTS fd_shared_test CASCADE")
        created = []
        for table, ddl in [
            ("users", "CREATE TABLE public.users (id serial PRIMARY KEY, email text, username text, hashed_password text)"),
            ("leads", "CREATE TABLE public.leads (id serial PRIMARY KEY, name text)"),
        ]:
            if not await raw.fetchval("SELECT to_regclass($1)", f"public.{table}"):
                await raw.execute(ddl)
                created.append(f"public.{table}")
        before = await raw.fetchval("SELECT count(*) FROM information_schema.columns WHERE table_schema='public' AND table_name='users'")

        with patch("app.database.postgres.settings") as s:
            s.DATABASE_SCHEMA = "fd_shared_test"
            database = Database(url)
            await database.connect()
        try:
            user_id = await database.create_user({"email": "a@b.co", "name": "A", "password_hash": "x", "role": "admin"})
            assert (await database.get_user_by_id(user_id))["role"] == "admin"
        finally:
            await database.disconnect()

        after = await raw.fetchval("SELECT count(*) FROM information_schema.columns WHERE table_schema='public' AND table_name='users'")
        assert before == after  # the other app's table is unchanged
        assert await raw.fetchval("SELECT count(*) FROM fd_shared_test.users") == 1
    finally:
        await raw.execute("DROP SCHEMA IF EXISTS fd_shared_test CASCADE")
        if created:
            await raw.execute(f"DROP TABLE IF EXISTS {', '.join(created)}")
        await raw.close()


def test_neon_pooled_url_uses_direct_endpoint():
    from app.database.postgres import _clean_dsn

    dsn = "postgresql://u:p@ep-cool-name-123-pooler.eu-central-1.aws.neon.tech/db?sslmode=require&channel_binding=require"
    out = _clean_dsn(dsn)
    assert "ep-cool-name-123.eu-central-1.aws.neon.tech" in out
    assert "-pooler" not in out and "channel_binding" not in out and "sslmode=require" in out


async def test_live_events_reach_other_server_processes(db):
    """Two app processes on one database: an event sent in one reaches sockets in the other."""
    import asyncio
    from app.services.realtime import PostgresBridge, RealtimeHub

    hub_a, hub_b = RealtimeHub(), RealtimeHub()
    bridge_a, bridge_b = PostgresBridge(hub_a), PostgresBridge(hub_b)
    await bridge_a.start(db)
    await bridge_b.start(db)
    try:
        assert bridge_a.active and bridge_b.active
        inbox_b = hub_b.subscribe(["handoff:h1"])
        await bridge_a.emit([("handoff:h1", {"type": "message", "message": {"id": "m1", "content": "At the end of November"}})])
        event = await asyncio.wait_for(inbox_b.get(), timeout=5)
        assert event["message"]["content"] == "At the end of November"

        # A message too long for NOTIFY still arrives, as an id the client fetches
        long_text = "x" * 9000
        await bridge_a.emit([("handoff:h1", {"type": "message", "message": {"id": "m2", "content": long_text}})])
        event = await asyncio.wait_for(inbox_b.get(), timeout=5)
        assert event["message"]["id"] == "m2" and event["message"]["truncated"] is True
    finally:
        await bridge_a.stop()
        await bridge_b.stop()


@pytest.mark.asyncio
async def test_batched_crawl_lease_lets_one_batch_work_at_a_time(db, site):
    job_id = await db.create_scheduled_crawl_job("kestrel", "https://kestrel.example")
    await db.create_crawl_progress(job_id, "kestrel", "https://kestrel.example", 50, [], [], "https://fd.example")

    first = await db.claim_crawl_progress(job_id, lease_seconds=300)
    assert first["queue"] == ["https://kestrel.example"] and first["failures"] == 1
    assert await db.claim_crawl_progress(job_id, lease_seconds=300) is None      # held
    assert await db.crawl_batch_state(job_id) == "active"

    # A batch that lost its lease may not write
    assert not await db.save_crawl_progress(job_id, "not-the-token", queue=[], visited=[],
                                            pages_crawled=9, pages_indexed=9)
    assert await db.save_crawl_progress(job_id, first["lease_token"], queue=["https://kestrel.example/a"],
                                        visited=["https://kestrel.example"], pages_crawled=1, pages_indexed=1)
    second = await db.claim_crawl_progress(job_id, lease_seconds=300)
    assert second["queue"] == ["https://kestrel.example/a"] and second["sitemap_read"]
    assert second["failures"] == 1                    # the finished batch reset the count
    assert not await db.finish_crawl_progress(job_id, first["lease_token"])
    assert await db.finish_crawl_progress(job_id, second["lease_token"])
    assert await db.crawl_batch_state(job_id) == "missing"


@pytest.mark.asyncio
async def test_expired_lease_shows_the_crawl_as_stalled(db, site):
    job_id = await db.create_scheduled_crawl_job("kestrel", "https://kestrel.example")
    await db.create_crawl_progress(job_id, "kestrel", "https://kestrel.example", 50, [], [], "https://fd.example")
    await db.claim_crawl_progress(job_id, lease_seconds=-1)          # a batch that died
    await db.pool.execute("UPDATE crawl_progress SET updated_at = updated_at - interval '5 minutes'")
    assert await db.crawl_batch_state(job_id) == "stalled"
    assert [c["job_id"] for c in await db.get_stalled_crawls()] == [job_id]
    again = await db.claim_crawl_progress(job_id, lease_seconds=300)
    assert again["failures"] == 2                     # the dead batch counts as a failure


@pytest.mark.asyncio
async def test_conversations_filter_by_dates_from_the_dashboard(db, site):
    """The dashboard's zoned dates, once parsed, work against the real database."""
    from app.routes.conversations import parse_utc_datetime
    await db.save_message("date-filter-1", "user", "Do you open on Friday?", site_id="kestrel")
    today = datetime.utcnow()
    rows, total = await db.get_conversations_paginated(
        site_id="kestrel",
        date_from=parse_utc_datetime((today - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S.000Z"), "date_from"),
        date_to=parse_utc_datetime((today + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S+05:00"), "date_to"),
    )
    assert total == 1 and rows[0]["session_id"] == "date-filter-1"
    _, none = await db.get_conversations_paginated(
        site_id="kestrel", date_from=parse_utc_datetime("2000-01-01T00:00:00Z", "d"),
        date_to=parse_utc_datetime("2000-01-02T00:00:00Z", "d"),
    )
    assert none == 0


async def test_ai_usage_counts_up_to_the_daily_limit_and_starts_again_next_day(db):
    day, next_day = datetime(2026, 11, 25).date(), datetime(2026, 11, 26).date()
    results = [await db.take_ai_request("global", day, 3) for _ in range(5)]
    assert results == [True, True, True, False, False]
    # refused requests are not counted
    assert await db.pool.fetchval("SELECT count FROM ai_usage WHERE key = 'global' AND day = $1", day) == 3
    assert await db.take_ai_request("global", next_day, 3) is True


async def test_deleting_a_site_removes_its_page_records(db):
    """Bug: page records had no site, so they stayed after the site was deleted."""
    for sid, url in (("pg1", "https://pg-kestrel.example"), ("pg2", "https://pg-kestrel.example.evil")):
        await db.create_site({"site_id": sid, "url": url, "name": sid, "config": {}})
    await db.save_page("https://www.pg-kestrel.example/a", "A", "x", site_id="pg1")
    await db.save_page("https://pg-kestrel.example/old", "Old", "x")              # saved before pages had a site
    await db.save_page("https://pg-kestrel.example.evil/b", "B", "x", site_id="pg2")
    assert await db.delete_site("pg1") is True
    left = {p["url"] for p in await db.get_all_pages() if "pg-kestrel" in p["url"]}
    assert left == {"https://pg-kestrel.example.evil/b"}
    assert await db.delete_site("pg1") is False
