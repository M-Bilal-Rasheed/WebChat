"""
Sitemap-first crawling that works on any website.

A sitemap lists pages that no link on the home page reaches. The order must give
a page limit a fair picture of the whole site, whatever the site calls its pages
(shop collections, blog categories, company sections), and tracking parameters
must not turn one page into many.
"""
import pytest

from app.config import Settings
from app.services.crawler import CrawlerService, clean_url, interleave_sitemaps, parse_sitemap, rank_pages

NS = "http://www.sitemaps.org/schemas/sitemap/0.9"


def urlset(urls, priorities=None):
    priorities = priorities or {}
    body = "".join(
        f"<url><loc>{u}</loc>" + (f"<priority>{priorities[u]}</priority>" if u in priorities else "") + "</url>"
        for u in urls
    )
    return f"<urlset xmlns='{NS}'>{body}</urlset>"


def index(urls):
    return f"<sitemapindex xmlns='{NS}'>" + "".join(f"<sitemap><loc>{u}</loc></sitemap>" for u in urls) + "</sitemapindex>"


class _Response:
    def __init__(self, status, text):
        self.status, self._text = status, text

    async def text(self):
        return self._text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _Session:
    def __init__(self, pages):
        self.pages = pages

    def get(self, url):
        return _Response(200, self.pages[url]) if url in self.pages else _Response(404, "")


# ------------------------------------------------------------------ URLs

def test_tracking_parameters_are_removed_but_real_ones_kept():
    assert clean_url("https://shop.example/?srsltid=AYCX9vIL") == "https://shop.example/"
    assert clean_url("https://shop.example/p?utm_source=x&gclid=1&page=2#top") == "https://shop.example/p?page=2"
    assert clean_url("https://shop.example/search?q=boys+shirts&_pos=1&_sid=a&_ss=r") == "https://shop.example/search?q=boys+shirts"


def test_sitemap_index_url_sets_and_priorities_are_read():
    parsed = parse_sitemap(index(["https://a.example/s/1.xml", "https://a.example/s/2.xml"]))
    assert parsed["sitemaps"] == ["https://a.example/s/1.xml", "https://a.example/s/2.xml"]
    parsed = parse_sitemap(urlset(["https://a.example/x", "https://a.example/y"], {"https://a.example/y": "0.9"}))
    assert parsed["pages"] == ["https://a.example/x", "https://a.example/y"]
    assert parsed["priority"] == {"https://a.example/y": 0.9}
    assert parse_sitemap("not xml")["pages"] == []


# ------------------------------------------------------------ ordering

def test_numbered_sitemaps_of_one_kind_take_turns_with_the_others():
    files = [f"https://a.example/sitemap/items/{i}.xml" for i in range(1, 6)] + ["https://a.example/sitemap/topics/1.xml"]
    ordered = interleave_sitemaps(files)
    assert ordered[:2] == ["https://a.example/sitemap/items/1.xml", "https://a.example/sitemap/topics/1.xml"]
    # also Yoast-style names (post-sitemap.xml, post-sitemap2.xml, category-sitemap.xml)
    wp = ["https://b.example/post-sitemap.xml", "https://b.example/post-sitemap2.xml", "https://b.example/category-sitemap.xml"]
    assert interleave_sitemaps(wp).index("https://b.example/category-sitemap.xml") < interleave_sitemaps(wp).index("https://b.example/post-sitemap2.xml")


@pytest.mark.parametrize("site", [
    # an online shop: 3 category pages among 40 product pages
    ("https://shop.example", "collections", "products"),
    # a blog: 3 category pages among 40 posts
    ("https://blog.example", "category", "2024"),
    # a company site: 3 service pages among 40 news items
    ("https://firm.example", "services", "news"),
])
def test_small_sections_are_covered_before_one_large_section_fills_the_limit(site):
    base, small, large = site
    items = [f"{base}/{large}/item-{n}" for n in range(40)]
    hubs = [f"{base}/{small}/topic-{n}" for n in range(3)]
    ranked = rank_pages(items + hubs + [f"{base}/about", f"{base}/contact"])
    first = ranked[:10]
    assert all(h in first for h in hubs)
    assert f"{base}/about" in first and f"{base}/contact" in first
    assert any(f"/{large}/" in u for u in first)  # the big section is still represented


def test_the_sites_own_priority_wins_inside_a_section():
    urls = [f"https://a.example/guides/g{n}" for n in range(5)]
    ranked = rank_pages(urls, {"https://a.example/guides/g4": 1.0})
    assert ranked[0] == "https://a.example/guides/g4"


# --------------------------------------------------------- end to end

@pytest.mark.asyncio
async def test_categories_listed_after_many_item_sitemaps_still_make_the_cut():
    """Bug: a store listing dozens of item sitemaps before its categories filled the limit with items."""
    base = "https://shop.example"
    pages = {
        f"{base}/robots.txt": f"Sitemap: {base}/sitemap.xml",
        f"{base}/sitemap.xml": index([f"{base}/sitemap/products/{i}.xml" for i in range(1, 6)] + [f"{base}/sitemap/collections/1.xml"]),
        f"{base}/sitemap/collections/1.xml": urlset([f"{base}/collections/boys-shirts"]),
    }
    for i in range(1, 6):
        pages[f"{base}/sitemap/products/{i}.xml"] = urlset([f"{base}/products/p{i}-{n}" for n in range(10)])
    urls = await CrawlerService()._sitemap_urls(_Session(pages), base, limit=12)
    assert f"{base}/collections/boys-shirts" in urls[:3]


@pytest.mark.asyncio
async def test_sitemap_pages_are_clean_and_same_site():
    base = "https://shop.example"
    session = _Session({
        f"{base}/robots.txt": f"User-agent: *\nSitemap: {base}/sitemap.xml\nSitemap: {base}/sitemap.xml\n",
        f"{base}/sitemap.xml": urlset([
            f"{base}/products/boys-poplin-shirt?srsltid=abc123",
            f"{base}/cdn/files/look.jpg",
            "https://other.example/products/not-ours",
        ]),
    })
    urls = await CrawlerService()._sitemap_urls(session, base, limit=100)
    assert urls == [f"{base}/products/boys-poplin-shirt"]


@pytest.mark.asyncio
async def test_a_site_without_a_sitemap_still_crawls_by_links():
    assert await CrawlerService()._sitemap_urls(_Session({}), "https://shop.example", limit=10) == []


def test_answers_use_six_passages():
    assert Settings(_env_file=None).RETRIEVAL_K == 6
