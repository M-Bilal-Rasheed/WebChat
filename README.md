# WebChat

WebChat is a self-hosted support assistant for websites. It reads your site and the documents you upload, answers visitor questions with a link to the page it used, and hands the chat to a person on your team when it should.

## Features

- **Answers with sources:** answers come from your crawled pages and uploaded PDF, Word (.docx), text, Markdown, CSV and HTML files. They appear as they are written, and each reply links its source.
- **Allowed websites:** list the websites where your chatbot may answer (any domain, including `*.vercel.app` previews); requests from any other website are refused, so a copied embed code cannot use your chatbot.
- **Chat link and QR code:** every site gets its own chat page, so owners can share a link or print a QR code without touching their website.
- **Embeddable widget:** one `<script>` tag on any site, with your colour, title and welcome message. Pick the corner the chat button sits in (top or bottom, left or right) from the dashboard; visitors can also drag the button anywhere on the page, and it stays there on their next visit.
- **Trained answers:** write the exact answer for important questions, or save one from a past conversation.
- **Human handoff:**
  - real-time chat between visitor and agent over WebSockets, with polling as a fallback (polling only on Vercel);
  - a live alert (sound, pop-up and browser notification) when a visitor asks for a person;
  - the chat is kept in the visitor's browser, so a visitor who leaves and comes back sees the replies sent meanwhile;
  - a live queue for support agents, with business hours and an offline message;
  - agents see unassigned chats plus their own.
- **Quick questions:** suggested questions on the welcome card, set per site.
- **Behaviour per site:** your own instructions, temperature and answer length for each site.
- **Conversations:** search, tags, notes, priority, status, ratings and export.
- **Daily AI limit:** `AI_DAILY_LIMIT` caps the AI answers per day for the whole app (5 by default, 0 for no limit). Trained answers and chats with a person keep working after it.
- **Analytics:** conversation volume, popular questions, most-cited sources and the handoff rate.
- **Crawling:** reads the site's sitemap first (so collections and products no link reaches are included), then follows links; tracking parameters are ignored. Re-crawls run daily, weekly, monthly or on a custom schedule, with include and exclude patterns, or at once with "Crawl now" for the number of pages you choose.
- **Accounts and roles:**
  - anyone can sign up as a site owner at `/signup` (turn this off with `ALLOW_SIGNUP=false`);
  - admin, site owner and support agent roles;
  - JWT sign-in, valid for 24 hours (`JWT_EXPIRE_HOURS`);
  - the admin password must be changed on first login.

## Tech stack

| Layer | Technology |
|---|---|
| API | FastAPI, Python 3.10+ |
| Database | PostgreSQL 13+ via asyncpg (Neon works out of the box) |
| Chat model | Groq (default model `openai/gpt-oss-120b`), OpenRouter, OpenAI or a local Ollama model |
| Retrieval | LangChain, FAISS or PostgreSQL pgvector, Sentence Transformers or fastembed (`all-MiniLM-L6-v2`, runs on your server) |
| Hosting | Any server with Python, or Vercel (`vercel.json`) |
| Frontend | Vanilla JavaScript and CSS, Chart.js |
| Widget | Standalone script, minified and obfuscated at build time |

## Getting started

### Requirements

- Python 3.10 or newer
- A PostgreSQL database. A free [Neon](https://neon.tech) project works.
- A [Groq](https://console.groq.com) API key
- Node.js 18 or newer, only if you rebuild the widget

### Install

```bash
cd backend
python -m venv venv
# Windows: venv\Scripts\activate    macOS/Linux: source venv/bin/activate
pip install -r requirements.txt
```

### Configure

```bash
cp .env.example .env
```

Set these values in `backend/.env`:

| Variable | Value |
|---|---|
| `DATABASE_URL` | Your PostgreSQL connection string, for example `postgresql://user:password@host/db?sslmode=require` |
| `GROQ_API_KEY` | Your Groq API key |
| `JWT_SECRET` | A random 64-character string |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` | The first admin account |
| `CRON_SECRET` | Vercel only: protects the daily crawl cron |

The tables are created automatically on first start (see `backend/app/database/schema.sql`).

Optional: set `DEMO_SITE_ID` to one of your site IDs to show the live chat widget on the landing page.

### Run

```bash
cd backend
uvicorn app.main:app --reload --port 8000
```

| URL | Page |
|---|---|
| http://localhost:8000 | Landing page |
| http://localhost:8000/signup | Create an account |
| http://localhost:8000/login | Sign in |
| http://localhost:8000/app | Dashboard |
| http://localhost:8000/api/docs | API reference |

### Deploy on Vercel

The whole app (API, dashboard, widget) deploys to Vercel as one project; `vercel.json` and `api/index.py` are already set up.

1. Import the repository in Vercel. Leave the framework preset on **Other**; `vercel.json` sets the build.
2. Add the environment variables: `DATABASE_URL`, `GROQ_API_KEY`, `JWT_SECRET`, `ADMIN_EMAIL`, `ADMIN_PASSWORD`, `CRON_SECRET` (any random string), and `SITE_URL` (your Vercel address).
   With `ENVIRONMENT=production`, also set `TRUSTED_HOSTS` and `CORS_ORIGINS` to your Vercel domain.
   Also set `VERCEL_SUPPORT_LARGE_FUNCTIONS=1`: the installed Python packages are larger than Vercel's standard 500 MB function limit. Do not copy `VECTOR_STORE_PROVIDER`, `EMBEDDINGS_PROVIDER` or `FAISS_INDEX_PATH` from a local `.env`.
3. Deploy. The tables, and the `vector` extension for pgvector, are created on the first request.

How it runs on Vercel:

- Page vectors are stored in PostgreSQL with pgvector, and embeddings use fastembed (the same `all-MiniLM-L6-v2` model without PyTorch), so nothing depends on the server's disk.
- A crawl runs as a chain of short batches. Each batch crawls for about 3 minutes, saves its place in the database and starts the next one, so large sites finish even though one function may run for only 5 minutes. If a batch stops, the dashboard's progress check or the daily cron picks the crawl up again.
- Scheduled re-crawls run from Vercel Cron once a day (`/api/cron/crawl`).
- Live handoff chat uses polling, because Vercel functions do not keep WebSocket connections open.

### Put the chat in front of visitors

Open a site in the dashboard and go to **Share & install**. There are two ways:

- **No code:** copy the chat link (`https://your-webchat-host/chat/YOUR_SITE_ID`) or download its QR code, and share it on WhatsApp, social profiles, emails or print.
- **On your website:** paste the embed code once before `</body>`. On WordPress, Wix or Shopify, use the site's custom code or footer code setting. It looks like this:

```html
<script src="https://your-webchat-host/widget/chatbot.js"
        data-site-id="YOUR_SITE_ID"
        data-api-url="https://your-webchat-host"></script>
```

## Project structure

```
api/index.py             Vercel entry point
vercel.json              Vercel build, routes and cron
requirements.txt         Python packages for Vercel
backend/
  app/
    main.py              FastAPI app, startup and static pages
    config.py            Settings from .env
    database/
      schema.sql         PostgreSQL schema (tables, keys, indexes)
      postgres.py        Data access in SQL (asyncpg)
      vector_store.py    FAISS index
    routes/              API endpoints (auth, sites, chat, handoff, analytics, realtime, ...)
    services/            Retrieval, LLM client, crawler, indexer, scheduler, auth
    models/schemas.py    Request and response models
frontend/
  landing.html, login.html, index.html   Landing page, sign in and sign up, dashboard
  chat.html                              Hosted chat page behind each site's chat link
  js/app.js, css/                        Dashboard logic and styles
  src/widget/chatbot.js                  Widget source
  widget/                                Built widget served to websites
```

## Privacy

- Conversations and accounts are stored in your own PostgreSQL database.
- Embeddings and vector search run on your server.
- When the chat model is Groq, OpenRouter or OpenAI, the visitor's question and the retrieved page text are sent to that provider to write the answer. Use `LLM_PROVIDER=ollama` to keep everything on your machine.
- API keys are read from `backend/.env`, which is never committed.

## License

MIT. See [LICENSE](LICENSE).
