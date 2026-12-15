"""
Some site firewalls refuse any User-Agent containing "crawler" (kababjeesfriedchicken.com answered
520 to "WebChat-Crawler/1.0", so the crawl found no pages). The crawler must send a name without
that word, and every place that fetches pages must send the same one.
"""
import pathlib

from app.services.crawler import CRAWLER_USER_AGENT

SERVICES = pathlib.Path(__file__).resolve().parents[2] / "app" / "services"


def test_the_user_agent_has_no_crawler_word_but_still_names_webchat():
    assert "crawler" not in CRAWLER_USER_AGENT.lower()
    assert "WebChatBot" in CRAWLER_USER_AGENT


def test_every_page_fetch_uses_the_shared_user_agent():
    for name in ("crawler.py", "batch_crawl.py"):
        src = (SERVICES / name).read_text(encoding="utf-8")
        assert '"User-Agent": CRAWLER_USER_AGENT' in src, name
        assert "WebChat-Crawler/1.0" not in src, name
