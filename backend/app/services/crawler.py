"""
Web crawler service for scraping websites.
"""
import asyncio
import re
import ssl
from typing import List, Dict, Set, Optional
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse
from xml.etree import ElementTree
import aiohttp
import certifi
from bs4 import BeautifulSoup
from loguru import logger

from app.config import settings
from app.database import get_database

# Some firewalls (Cloudflare rules, hosting WAFs) refuse any User-Agent with the word "crawler",
# so the crawler names itself as a bot that the site owner can still recognise.
CRAWLER_USER_AGENT = "Mozilla/5.0 (compatible; WebChatBot/1.0; +https://webchat.ledgergeeks.io)"


# Query parameters that only track visits (Google, ads, Shopify search) and never change a page
_TRACKING_PARAMS = re.compile(r"^(utm_.*|srsltid|gclid|gbraid|wbraid|fbclid|msclkid|mc_cid|mc_eid|_pos|_sid|_ss|_psq|_v)$", re.I)
_SKIP_EXTENSIONS = (".pdf", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".zip", ".mp4", ".xml", ".gz")
MAX_SITEMAPS = 50  # child sitemaps read from one sitemap index


def clean_url(url: str) -> str:
    """Drop the #fragment and tracking parameters, keep everything that changes the page."""
    parsed = urlparse(url)
    query = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if not _TRACKING_PARAMS.match(k)]
    cleaned = f"{parsed.scheme}://{parsed.netloc}{parsed.path or '/'}"
    if query:
        cleaned += "?" + urlencode(query)
    return cleaned


def parse_sitemap(xml_text: str) -> Dict:
    """Read a sitemap index or URL set.

    Returns {"sitemaps": [...], "pages": [...], "priority": {url: 0.0-1.0}}; the
    priority is the site's own <priority> hint when it gives one.
    """
    out: Dict = {"sitemaps": [], "pages": [], "priority": {}}
    try:
        root = ElementTree.fromstring(xml_text.encode("utf-8") if isinstance(xml_text, str) else xml_text)
    except ElementTree.ParseError:
        return out
    is_index = root.tag.rsplit("}", 1)[-1].lower() == "sitemapindex"
    for entry in root:
        fields = {child.tag.rsplit("}", 1)[-1].lower(): (child.text or "").strip() for child in entry}
        loc = fields.get("loc")
        if not loc:
            continue
        if is_index:
            out["sitemaps"].append(loc)
        else:
            out["pages"].append(loc)
            try:
                out["priority"][loc] = float(fields["priority"])
            except (KeyError, ValueError):
                pass
    return out


def _family(url: str) -> str:
    """Sitemaps that differ only by a number belong together (products/1.xml, products/2.xml)."""
    parsed = urlparse(url)
    return re.sub(r"\d+", "", parsed.path + "?" + parsed.query)  # post-sitemap.xml and post-sitemap2.xml too


def interleave_sitemaps(urls: List[str]) -> List[str]:
    """First file of every sitemap family, then the second of each, and so on.

    A site that lists dozens of numbered sitemaps for one kind of page (often
    products or posts) can no longer crowd out its other sitemaps.
    """
    families: Dict[str, List[str]] = {}
    for url in dict.fromkeys(urls):
        families.setdefault(_family(url), []).append(url)
    groups = list(families.values())
    ordered: List[str] = []
    for i in range(max((len(g) for g in groups), default=0)):
        ordered.extend(g[i] for g in groups if i < len(g))
    return ordered


def _section(url: str) -> str:
    segments = [seg for seg in urlparse(url).path.split("/") if seg]
    return segments[0].lower() if len(segments) > 1 else ""  # top-level pages form one section


def rank_pages(urls: List[str], priority: Optional[Dict[str, float]] = None) -> List[str]:
    """Order sitemap pages so a page limit covers the whole site, not one corner of it.

    Pages are grouped by their first path segment (/pages, /blog, /shop, ...).
    Smaller sections come first: they are usually overviews, categories and
    information pages, while very large sections are individual items. Sections
    then take turns, so each one is represented. Inside a section the site's own
    <priority> and shorter paths come first. Nothing here depends on how a
    particular site names its pages.
    """
    priority = priority or {}
    sections: Dict[str, List[str]] = {}
    for position, url in enumerate(dict.fromkeys(urls)):
        sections.setdefault(_section(url), []).append(url)
    order = {u: i for i, u in enumerate(urls)}
    for name, members in sections.items():
        members.sort(key=lambda u: (-priority.get(u, 0.5), urlparse(u).path.count("/"), order[u]))
    groups = sorted(sections.values(), key=len)
    ranked: List[str] = []
    for i in range(max((len(g) for g in groups), default=0)):
        ranked.extend(g[i] for g in groups if i < len(g))
    return ranked


def no_pages_message(errors: List[str]) -> str:
    """Why a crawl found no pages, in words a site owner understands."""
    if any("bot protection" in e.lower() or "rate limited" in e.lower() for e in errors):
        return "Site has bot protection - cannot crawl automatically"
    if any("forbidden" in e.lower() for e in errors):
        return "Site is blocking crawlers (403 Forbidden)"
    if errors:
        return f"No pages found: {errors[0]}"
    return "No pages found"


class CrawlerService:
    """Service for crawling websites and extracting content."""

    def __init__(self):
        self.visited_urls: Set[str] = set()
        self.pages: List[Dict] = []
        self.errors: List[str] = []
        self.job_id: Optional[str] = None

    async def crawl(
        self,
        start_url: str,
        max_pages: int = None,
        include_patterns: List[str] = None,
        exclude_patterns: List[str] = None,
        job_id: str = None
    ) -> List[Dict]:
        """
        Crawl a website starting from the given URL.

        Args:
            start_url: The starting URL to crawl
            max_pages: Maximum number of pages to crawl
            include_patterns: URL patterns to include (regex)
            exclude_patterns: URL patterns to exclude (regex)
            job_id: Crawl job ID for progress tracking

        Returns:
            List of crawled pages with content
        """
        self.visited_urls = set()
        self.pages = []
        self.errors = []
        self.job_id = job_id

        max_pages = max_pages or settings.MAX_PAGES
        include_patterns = include_patterns or []
        exclude_patterns = exclude_patterns or []

        # Compile regex patterns
        include_regex = [re.compile(p) for p in include_patterns] if include_patterns else None
        exclude_regex = [re.compile(p) for p in exclude_patterns] if exclude_patterns else None

        # Parse base domain
        start_url = clean_url(start_url)
        parsed_start = urlparse(start_url)
        base_domain = f"{parsed_start.scheme}://{parsed_start.netloc}"

        # Queue for BFS crawling (the sitemap is added once the session is open)
        queue = [start_url]

        # Verify HTTPS against Mozilla's CA bundle (certifi) so crawling works the same on
        # every OS, including Windows machines whose Python has no system certificates.
        ssl_context = ssl.create_default_context(cafile=certifi.where())
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=30),
            headers={"User-Agent": CRAWLER_USER_AGENT},
            connector=aiohttp.TCPConnector(ssl=ssl_context),
        ) as session:
            # The sitemap lists every page, including ones no link on the home page reaches
            sitemap_pages = await self._sitemap_urls(session, base_domain, limit=max_pages * 4)
            queue.extend(u for u in sitemap_pages if u != start_url)
            if sitemap_pages:
                logger.info(f"Sitemap: {len(sitemap_pages)} pages queued for {base_domain}")

            while queue and len(self.pages) < max_pages:
                # Take the next group of pages and fetch them at the same time
                wave = self.next_wave(queue, self.visited_urls, include_regex, exclude_regex)
                if not wave:
                    break

                for url, page_data in zip(wave, await self.fetch_many(session, wave)):
                    if not page_data or len(self.pages) >= max_pages:
                        continue
                    self.pages.append(page_data)

                    # Extract links and add to queue
                    for link in self._extract_links(page_data["html"], base_domain, url):
                        if link not in self.visited_urls:
                            queue.append(link)
                    logger.info(f"Crawled: {url} ({len(self.pages)}/{max_pages})")

                # Update job progress
                if self.job_id:
                    db = await get_database()
                    await db.update_crawl_job(self.job_id, pages_crawled=len(self.pages))

                # Respect crawl delay (once per group, not per page)
                await asyncio.sleep(settings.CRAWL_DELAY)

        logger.info(f"Crawl complete. Total pages: {len(self.pages)}")
        return self.pages

    def next_wave(
        self,
        queue: List[str],
        visited: Set[str],
        include_regex: List[re.Pattern] = None,
        exclude_regex: List[re.Pattern] = None,
    ) -> List[str]:
        """Take up to CRAWL_CONCURRENCY new, allowed URLs off the front of the queue (marked visited)."""
        wave: List[str] = []
        while queue and len(wave) < max(1, settings.CRAWL_CONCURRENCY):
            url = queue.pop(0)
            if url in visited or not self._should_crawl(url, include_regex, exclude_regex):
                continue
            visited.add(url)
            wave.append(url)
        return wave

    async def fetch_many(self, session: aiohttp.ClientSession, urls: List[str]) -> List[Optional[Dict]]:
        """Fetch several pages at the same time; a page that fails gives None, in the same order as urls."""
        results = await asyncio.gather(*(self._fetch_page(session, u) for u in urls), return_exceptions=True)
        pages: List[Optional[Dict]] = []
        for url, result in zip(urls, results):
            if isinstance(result, Exception):
                self.errors.append(f"Error crawling {url}: {result}")
                logger.error(self.errors[-1])
                result = None
            pages.append(result)
        return pages

    async def _fetch_page(
        self,
        session: aiohttp.ClientSession,
        url: str
    ) -> Optional[Dict]:
        """Fetch a single page and extract content."""
        try:
            async with session.get(url) as response:
                if response.status == 403:
                    logger.warning(f"Access forbidden (403) for {url} - site may be blocking crawlers")
                    self.errors.append(f"Access forbidden: {url}")
                    return None
                elif response.status == 429:
                    logger.warning(f"Rate limited (429) for {url} - site has bot protection")
                    self.errors.append(f"Bot protection/rate limited: {url}")
                    return None
                elif response.status != 200:
                    logger.debug(f"HTTP {response.status} for {url}")
                    return None

                content_type = response.headers.get("content-type", "")
                if "text/html" not in content_type:
                    return None

                html = await response.text()

                # Parse HTML
                soup = BeautifulSoup(html, "html.parser")

                # Remove unwanted elements
                for element in soup.find_all(["script", "style", "nav", "footer", "header", "aside"]):
                    element.decompose()

                # Extract title
                title = ""
                if soup.title:
                    title = soup.title.string or ""
                elif soup.find("h1"):
                    title = soup.find("h1").get_text(strip=True)

                # Extract main content
                main_content = soup.find("main") or soup.find("article") or soup.find("body")

                if main_content:
                    # Get text content
                    text = main_content.get_text(separator="\n", strip=True)
                    # Clean up whitespace
                    text = re.sub(r'\n{3,}', '\n\n', text)
                    text = re.sub(r' {2,}', ' ', text)
                else:
                    text = soup.get_text(separator="\n", strip=True)

                # Skip pages with very little content
                if len(text) < 100:
                    return None

                return {
                    "url": url,
                    "title": title.strip(),
                    "content": text,
                    "html": html,
                    "metadata": {
                        "content_length": len(text),
                        "word_count": len(text.split())
                    }
                }

        except Exception as e:
            logger.error(f"Error fetching {url}: {e}")
            return None

    def _extract_links(self, html: str, base_domain: str, current_url: str) -> List[str]:
        """Extract links from HTML."""
        soup = BeautifulSoup(html, "html.parser")
        links = []

        for anchor in soup.find_all("a", href=True):
            href = anchor["href"]

            # Skip empty, javascript, and anchor links
            if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
                continue

            # Make absolute URL
            absolute_url = urljoin(current_url, href)
            parsed = urlparse(absolute_url)

            # Only include links from same domain
            if f"{parsed.scheme}://{parsed.netloc}" != base_domain:
                continue

            # Remove fragments and tracking parameters
            link = clean_url(absolute_url)

            # Skip file downloads
            if urlparse(link).path.lower().endswith(_SKIP_EXTENSIONS):
                continue

            links.append(link)

        return list(set(links))

    async def _sitemap_urls(self, session: aiohttp.ClientSession, base_domain: str, limit: int) -> List[str]:
        """Same-site page URLs from robots.txt sitemaps (or /sitemap.xml), ordered to cover the site."""
        host = urlparse(base_domain).netloc
        queue: List[str] = []
        try:
            async with session.get(f"{base_domain}/robots.txt") as response:
                if response.status == 200:
                    for line in (await response.text()).splitlines():
                        if line.lower().startswith("sitemap:"):
                            queue.append(line.split(":", 1)[1].strip())
        except Exception as e:
            logger.debug(f"robots.txt not read for {base_domain}: {e}")
        if not queue:
            queue = [f"{base_domain}/sitemap.xml"]

        pages: List[str] = []
        priority: Dict[str, float] = {}
        seen: Set[str] = set()
        while queue and len(seen) < MAX_SITEMAPS:
            sitemap = queue.pop(0)
            if sitemap in seen or urlparse(sitemap).netloc != host:
                continue
            seen.add(sitemap)
            try:
                async with session.get(sitemap) as response:
                    if response.status != 200:
                        continue
                    found = parse_sitemap(await response.text())
            except Exception as e:
                logger.debug(f"Sitemap {sitemap} not read: {e}")
                continue
            # Child sitemaps take turns by family, so no single kind fills the budget
            queue = interleave_sitemaps(queue + found["sitemaps"])
            for url in found["pages"]:
                cleaned = clean_url(url)
                if urlparse(cleaned).netloc == host and not urlparse(cleaned).path.lower().endswith(_SKIP_EXTENSIONS):
                    pages.append(cleaned)
                    if url in found["priority"]:
                        priority[cleaned] = found["priority"][url]

        return rank_pages(pages, priority)[:limit]

    def _should_crawl(
        self,
        url: str,
        include_regex: List[re.Pattern] = None,
        exclude_regex: List[re.Pattern] = None
    ) -> bool:
        """Check if URL should be crawled based on patterns."""
        # Check exclude patterns first
        if exclude_regex:
            for pattern in exclude_regex:
                if pattern.search(url):
                    return False

        # If include patterns specified, URL must match at least one
        if include_regex:
            return any(pattern.search(url) for pattern in include_regex)

        return True

    def get_stats(self) -> Dict:
        """Get crawl statistics."""
        return {
            "pages_crawled": len(self.pages),
            "urls_visited": len(self.visited_urls),
            "errors": len(self.errors),
            "error_messages": self.errors[:10]  # First 10 errors
        }
