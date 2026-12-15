# WebChat: Business Requirements Document

| Field | Detail |
| --- | --- |
| Product | WebChat |
| Category | AI: support chatbot for websites with live human handoff |
| Version | 1.1 |
| Owner | LedgerGeeks |
| Date | 14 December 2026 |
| Status | Final: built and tested end to end on a local server on 14 December 2026 |
| Original project | Open-source website chatbot by an external author, rebranded and extended (portfolio project) |

## 1. Product overview

WebChat is a self-hosted AI support assistant for websites. A business owner signs up, enters the website address, and WebChat reads the site and any uploaded PDF, Word (.docx), text, Markdown, CSV or HTML files. Visitors then ask questions in a chat window and get short answers taken from that content, each with a link to the page it came from.

When the bot should not answer alone, the visitor taps "Person" and a member of the team takes the chat live from the dashboard. Around that core, WebChat adds trained answers, quick questions, per-site behaviour, a chat link and QR code, allowed websites, scheduled re-crawls, conversations, analytics and team roles. It runs on any Python server with PostgreSQL (the live site runs on a VPS), or as one Vercel project.

## 2. Problem statement

Small businesses get the same questions all day: opening hours, prices, delivery, returns, bookings. Staff answer them by hand, visitors wait or leave, and questions after hours go unanswered.

Generic chatbots either invent answers that are not on the site, need weeks of scripted setup, or cost a monthly fee per seat. Pure AI bots also leave the visitor stuck when a real person is needed, and the business cannot see what was asked.

The people with this problem:

- Small shops and service businesses with a website but no support team on duty all day
- Online stores with hundreds of product and collection pages that visitors cannot search well
- Agencies that set up websites for clients and want to add a support chat without writing code

## 3. Target users

| Persona | Role | Goal | Pain point |
| --- | --- | --- | --- |
| Nadia, clinic owner | Runs Kestrel Physio, a small physiotherapy clinic with a 12-page website | Answer booking, price and parking questions at any hour | The clinic phone rings all day with the same five questions |
| Usman, store manager | Manages an online clothing store with about 2,700 product and collection pages | Let shoppers find prices and sizes without waiting for a reply | Visitors cannot search the catalogue well and leave without buying |
| Amira, support agent | Team member who handles live chats | See which visitor needs a person and reply fast with the full history | Requests arrive by phone, email and social media with no context |
| Hamid, agency developer | Builds client websites on WordPress, Shopify and Next.js | Add a support chat to each client site with one script tag | Each chatbot product needs its own setup and a monthly fee |
| Platform admin | Runs the WebChat server | Manage owners, agents and the platform settings | Needs one place to see all sites and keep the AI usage under control |

## 4. Value proposition

- Answers from the business's own content. The bot answers only from crawled pages, uploaded files and trained answers, and each reply links its source so it can be checked.
- Set up in minutes. Enter a URL, wait for the crawl, then paste one script tag or share a chat link and QR code. No website change is needed for the link.
- AI and people in one window. A visitor can ask for a person at any time; the agent gets a live alert and the full conversation.
- Only on the owner's websites. The owner lists the websites allowed to use the chatbot; a copied embed code does not work anywhere else.
- Self-hosted and cheap to run. Conversations stay in the owner's PostgreSQL database, embeddings run on the server, and the whole product deploys to one Vercel project or any Python host.

Compared with alternatives: hosted chat tools such as Intercom or Tidio charge per seat and keep the data on their servers. Scripted bots need every question written by hand. General AI chat tools invent answers that are not on the site.

## 5. Goals and success metrics

These are product targets for this version. They are not yet measured in production.

| Goal | Metric | Target |
| --- | --- | --- |
| Fast setup | Time from sign-up to a working chatbot on a 50-page site | Under 10 minutes, including the crawl |
| Grounded answers | Answers that cite a source page, file or trained answer | 100% of answers from content |
| Fast answers | Time to the first word of an answer (streaming) | Under 3 seconds |
| Fast handoff | Time for an agent reply to reach the visitor | Under 1 second with WebSockets; under 3 seconds with polling on Vercel |
| Nothing missed | Handoff requests that raise an alert on the dashboard | 100%, on any dashboard page |
| Chat survives a reload | Visitors who come back to the page and see the agent's replies | 100% |
| Allowed websites only | Chat requests from a website not on the list that are refused | 100% (HTTP 403) |
| Large sites finish | Crawls of 500+ pages that complete on Vercel | 100%, run as a chain of batches |

## 6. Scope

### In scope (v1.0)

- Landing page with an animated preview of a question going from the visitor to your pages and on to a person, replaying on its own, features and a sign-up call to action
- Sign-up, sign-in and a first-login password change for the admin
- Dashboard with one sidebar: Sites, Conversations, Handoffs, Analytics, Team, Settings and Help
- Site setup from a URL, with a crawl that reads the sitemap first and then follows links (up to 1,000 pages)
- Document upload: PDF, Word (.docx), text, Markdown, CSV and HTML files up to 50 MB; a chatbot can also be made from documents only, without a website
- Site tabs: Appearance, Share & install, Websites, Behavior, Quick questions, Training, Handoff and Crawling
- Embeddable widget (one script tag) with colour, title, welcome message, corner position and a draggable button
- Hosted chat page and QR code for each site
- Answers with numbered source links, streamed as they are written
- Trained answers (question and exact answer), also saved from a past conversation
- Live human handoff with business hours, an offline message, alerts and real-time chat
- Conversations with search, date range, tags, notes, priority, status, rating and export (CSV or JSON)
- Analytics for 7, 30 and 90 days: volume, popular questions, sources used and handoff rate
- Roles: admin, site owner and support agent
- Scheduled re-crawls: daily, weekly, monthly or a custom schedule, and "Crawl now" with a page count
- A daily limit on AI answers for the whole app
- Deployment on any Python server or as one Vercel project

### Out of scope (v1.0)

- Crawling pages that need JavaScript to show their content
- Long-term memory of a visitor across sessions (the table exists but is not used)
- Payments, plans and usage billing
- Email or WhatsApp channels; chat runs only in the widget and the chat page
- Lead capture forms and pop-up triggers (removed in this version)
- A mobile app for agents
- Reading PowerPoint, Excel, old Word (.doc) and scanned PDF files
- Password reset by email (the owner resets an agent, the admin resets an owner)
- Languages other than English in the dashboard

## 7. Functional requirements

| ID | Requirement |
| --- | --- |
| FR-1 | The system shall show a landing page with a headline, a "Get started free" button that opens sign-up, an animated preview (visitor, your pages, you) that replays every few seconds, and a feature list. |
| FR-2 | The system shall let anyone create a site-owner account at /signup with a name, email and a strong password, unless ALLOW_SIGNUP is false. |
| FR-3 | The system shall sign users in with a JWT valid for 24 hours and ask the first admin to change the password on first login. |
| FR-4 | The system shall create a site from a URL and a page limit (1 to 1,000), start a crawl and show its progress. |
| FR-5 | The crawler shall read the site's sitemap files first, then follow links on the same site, ignore tracking parameters, and give each section of the site (shop, blog, pages) a fair share of the page limit. |
| FR-6 | The system shall cut each page into chunks of about 1,000 characters with a 200-character overlap, turn each chunk into a vector, and store it tagged with the site. |
| FR-7 | The system shall accept PDF, Word (.docx), text, Markdown, CSV and HTML files up to 50 MB each, add their text to the site's knowledge, and refuse any other type or a file without text with a clear reason. A site can be made from documents only. |
| FR-8 | Deleting a site, a page or a document shall remove its content from the search index, so the bot stops using it. A deleted site's trained answers, page records and schedule go too, and its chat answers with "not found". |
| FR-9 | The chat shall first check the site's trained answers and reply with one directly when the question matches with a similarity of 0.85 or more. Trained answers do not use the AI or count against the daily limit. |
| FR-10 | Otherwise the chat shall search only that site's content, give the best 6 passages and the last 4 messages to the chat model, and stream the answer with numbered source links. |
| FR-11 | The chat model shall answer only from the passages and the conversation, never invent prices, times or policies, and say it is not sure when it lacks information. |
| FR-12 | Each site shall have its own instructions, temperature (default 0.3) and answer length, used for every answer. |
| FR-13 | The site owner shall set the widget colour, title, welcome message, quick questions and the button corner; visitors can drag the button and it stays where they leave it. |
| FR-14 | Each site shall have a hosted chat page (/chat/<site id>) and a downloadable QR code for that page. |
| FR-15 | The owner shall list the allowed websites (host, host with port, or *.domain). Chat from any other website shall be refused with HTTP 403 and the widget shall remove itself. |
| FR-16 | A visitor shall be able to ask for a person. Inside business hours the request joins the queue with the last messages; outside them the visitor sees the offline message and can leave an email. |
| FR-17 | A new handoff request shall raise an alert on any dashboard page: a sound, a pop-up with "Open chat", a badge and a browser notification. |
| FR-18 | Agent and visitor messages shall arrive in real time over WebSockets, with polling as the fallback and the only mode on Vercel. |
| FR-19 | The handoff chat shall be kept in the visitor's browser, so a visitor who leaves and comes back sees the replies sent meanwhile. |
| FR-20 | Conversations shall be listed per site with search, a date range, tags, notes, priority, status, read state and rating, and exported as CSV or JSON. |
| FR-21 | The owner shall save a bot answer from a past conversation as a trained answer. |
| FR-22 | Analytics shall show conversation volume, popular questions, most-used sources and the handoff rate for 7, 30 or 90 days. |
| FR-23 | Admins and owners shall add support agents and give them access to chosen sites; agents see only Sites, Conversations and Handoffs, and only unassigned chats plus their own. Crawls, trained answers, settings and analytics are for the owner and the admin. |
| FR-24 | Re-crawls shall run on a daily, weekly, monthly or custom schedule, (times in UTC; a wrong custom schedule is refused), and on demand with "Crawl now". "Crawl now" takes a page count from 1 to 1,000; left empty, it uses the last one. |
| FR-25 | On Vercel, a crawl shall run as a chain of batches of about 3 minutes, save its place in the database, and be resumed by the dashboard or the daily cron if a batch stops. |
| FR-26 | All times shall be stored in UTC and shown in the user's local time. |
| FR-27 | The system shall allow a set number of AI answers per day (AI_DAILY_LIMIT, 5 by default, 0 for no limit) for all sites together, starting again at midnight UTC. After that the visitor sees a clear message and can talk to a person; trained answers keep working. |
| FR-28 | If the AI does not answer within 60 seconds or fails, the visitor shall see a short message to try again, without technical details, and can keep chatting. |

## 8. User stories and flows

### User stories

1. As a clinic owner, I want to add my website by its URL so that the bot learns my services without me writing anything.
2. As a store manager, I want the bot to link the page it used so that shoppers and I can check every answer.
3. As a site owner, I want to write the exact answer for important questions so that the bot never gets them wrong.
4. As a site owner, I want to share a chat link or QR code so that customers can chat even without a website change.
5. As a site owner, I want the chatbot to answer only on my websites so that nobody else can use it with my embed code.
6. As a visitor, I want to ask for a person in the same chat so that I am not stuck with the bot.
7. As a support agent, I want an alert and the full conversation when a visitor asks for me so that I can reply fast.
8. As a site owner, I want to see what visitors ask most so that I can improve my pages and trained answers.

### Main flow: sign up, add a site, install

1. The owner opens the landing page and clicks "Get started free".
2. The owner creates an account and lands on the dashboard.
3. The owner clicks "Add site", enters the website URL and a page limit.
4. The crawler reads the sitemap, downloads the pages, keeps only their main text, cuts it into chunks and stores their vectors. The dashboard shows the progress.
5. The owner optionally uploads PDF or Word files and writes trained answers.
6. In Appearance the owner sets the colour, title, welcome message and button corner.
7. In Websites the owner lists the websites where the chatbot may answer.
8. In Share & install the owner copies the script tag into the website, or shares the chat link or QR code.

### Flow: a visitor asks a question

1. The visitor opens the chat and picks a quick question or types one.
2. The server checks that the page is on an allowed website.
3. A matching trained answer is sent at once. Otherwise the server finds the 6 closest passages of that site.
4. The chat model writes a short answer from those passages; it appears word by word with numbered source links.
5. The visitor rates the answer with thumbs up or down.

### Flow: handoff to a person

1. The visitor taps "Person". The widget checks business hours.
2. Outside hours, the visitor sees the offline message and can leave an email.
3. Inside hours, a handoff request with the last messages joins the queue. The dashboard plays a sound, shows a pop-up and a badge, and sends a browser notification.
4. The agent clicks "Open chat", reads the history, accepts the chat and replies.
5. Messages travel both ways in real time. If the visitor closes the page and comes back, the replies are still there.
6. The agent resolves the chat; it stays in Conversations with its notes and tags.

### Flow: a long crawl on Vercel

1. The owner starts a crawl of 500 pages.
2. The first batch crawls for about 3 minutes, saves the queue and the visited pages in the database, and starts the next batch.
3. Batches continue until the queue is empty or the page limit is reached; the job is then marked completed.
4. If a batch stops, the dashboard's progress check or the daily cron starts it again. After 3 failed batches the crawl is marked failed with the reason.

## 9. Non-functional requirements

### Security

- API keys, the database URL and the JWT secret live only in backend/.env (or Vercel environment variables). .env is ignored by git and .env.example holds placeholders only.
- Passwords are hashed with bcrypt. New passwords need at least 8 characters with mixed character types, and the first admin must change the default password.
- Every dashboard route needs a signed-in user, and each user reads and changes only their own sites. Visitor chats, the page index and crawls that cover every site are for the admin only.
- Chat requests are checked against the site's allowed websites, matched by host and port; others get HTTP 403.
- The public widget routes accept any origin (they use no cookies); the dashboard API accepts only the configured origins and trusted hosts.
- The chat route is rate-limited to 20 requests per minute per IP, and AI answers have a daily limit for the whole app.
- The handoff WebSocket checks the visitor's session, and the agent socket checks the agent's token.
- On Vercel, each crawl batch needs a per-job HMAC key, and the cron route needs the CRON_SECRET bearer token.
- Links in widget branding accept only http and https, so a script cannot be injected into the chat page.
- Security headers are sent on every response.

### Privacy

- Accounts, conversations and handoff chats are stored in the owner's own PostgreSQL database.
- Embeddings and vector search run on the owner's server; page content is not sent anywhere to be indexed.
- To write an answer, the visitor's question, the last messages and the matched passages are sent to the chat model provider (Groq by default, OpenRouter or OpenAI by setting). LLM_PROVIDER=ollama keeps everything on the owner's machine.
- The visitor's handoff chat is kept in their own browser so it survives a reload.

### Performance

- Answers stream word by word; with Groq the first words appeared after 0.3 to 1.6 seconds in the local test.
- The embedding model is loaded and used once at start-up, so the first visitor does not wait for it. The server log shows how long each answer spent on search and on the AI.
- Retrieval sends only 6 passages of at most 900 characters and the last 4 messages, which keeps prompts small and fast.
- Handoff messages arrive in about 0.13 seconds over WebSockets; polling every 2.5 seconds is the fallback.
- The widget is minified and obfuscated; static files are sent with Cache-Control: no-cache, so updates show at once and unchanged files return 304.

### Reliability

- All tables live in their own webchat schema, so WebChat can share a Neon database with other projects.
- A Neon pooler URL is changed to the direct endpoint automatically.
- Handoff updates go through PostgreSQL LISTEN/NOTIFY, so several workers stay in sync; sockets reconnect on their own.
- A crawl skips a broken page instead of stopping, and records up to 3 errors with a readable reason.
- On Vercel, one lease token lets only one batch work on a crawl at a time; stalled crawls are resumed.

### Usability and accessibility

- One sidebar; site settings sit in tabs. No horizontal scroll on any dashboard page from 390 px phones to 1440 px desktops.
- Animations turn off for users who set "reduce motion" in their system.
- Tabs, buttons and the widget carry ARIA roles and labels; colour is always paired with words.

### Maintainability

- Plain SQL through asyncpg in one data-access module; the schema is created on start-up.
- Backend: 558 tests pass (13 skipped), including real PostgreSQL tests. Frontend: 84 Jest tests on the real widget and dashboard code. Playwright: 12 end-to-end flows in normal mode; 5 more for Vercel mode, last run for version 1.0.

## 10. System architecture

```mermaid
flowchart LR
  subgraph Visitor[Visitor's browser]
    W[Widget script or chat page]
  end
  subgraph Owner[Owner and agent browser]
    D[Dashboard]
  end
  W -- chat, handoff --> API
  D -- JWT --> API
  subgraph Server[FastAPI server]
    API[API routes] --> Origin[Allowed websites check]
    Origin --> RAG[RAG engine]
    RAG --> QA[Trained answers]
    RAG --> Emb[Embeddings: all-MiniLM-L6-v2]
    API --> Crawler[Crawler and indexer]
    API --> RT[Realtime: WebSockets, LISTEN/NOTIFY]
  end
  Crawler -- sitemap and pages --> Site[Owner's website]
  Crawler --> Emb
  Emb --> VS[(Vectors: FAISS or pgvector)]
  RAG --> VS
  RAG -- question and passages --> LLM[Groq or OpenRouter: openai/gpt-oss-120b]
  API --> PG[(PostgreSQL / Neon: webchat schema)]
  RT --> PG
  Cron[Scheduler or Vercel Cron] --> Crawler
```

The widget (or the hosted chat page) sends each question to the FastAPI server. The server checks that the page is on an allowed website, tries the site's trained answers, then searches that site's vectors, sends the best passages to the chat model and streams the answer back with sources. The dashboard uses the same API with a JWT. Accounts, sites, conversations and handoffs are stored in PostgreSQL; handoff messages reach both sides over WebSockets.

Local and deployed setups. Locally and on a VPS, uvicorn serves the API, the dashboard and the widget together; vectors are stored with FAISS on disk, embeddings use Sentence Transformers, and APScheduler runs re-crawls. The live site runs this way on a VPS behind nginx, and GitHub Actions deploys each push to main. On Vercel, the same app runs as one Python function (api/index.py): vectors move into PostgreSQL with pgvector, embeddings use fastembed (the same model without PyTorch), crawls run as a chain of batches, re-crawls run from Vercel Cron once a day, and handoff chat uses polling because Vercel functions do not keep WebSockets open.

## 11. Tech stack

Versions are those installed and tested in the development environment.

| Layer | Technology | Version |
| --- | --- | --- |
| Language | Python | 3.12 (3.10+ supported) |
| API framework | FastAPI on Uvicorn | 0.162.4, 0.54.0 |
| Validation and settings | Pydantic, pydantic-settings | 2.14.3 |
| Database | PostgreSQL (Neon) via asyncpg, plain SQL | PostgreSQL 13+, asyncpg 0.32.0 |
| Vector store (local) | FAISS (faiss-cpu) | 1.16.0 |
| Vector store (Vercel) | PostgreSQL pgvector via psycopg | psycopg 3.3.9 |
| Embeddings (local) | Sentence Transformers, all-MiniLM-L6-v2 (384 dimensions) | 6.2.0 |
| Embeddings (Vercel) | fastembed, the same model in ONNX | 0.9.1 |
| RAG tooling | LangChain, langchain-community, langchain-text-splitters | 1.4.10, 0.4.2, 1.1.3 |
| Chat model | Groq, default model openai/gpt-oss-120b (OpenRouter, OpenAI or a local Ollama model optional) | n/a |
| Crawling | aiohttp, BeautifulSoup | 3.14.5, 4.15.0 |
| Document reading | pypdf, docx2txt, BeautifulSoup (text, Markdown and CSV read directly) | 7.0.1, 0.9 |
| Auth | python-jose (JWT, HS256), bcrypt | 3.5.0, 5.0.0 |
| Rate limiting | slowapi | 0.1.10 |
| Scheduler (local) | APScheduler | 3.11.3 |
| QR codes | segno | 1.6.6 |
| Logging | loguru | 0.7.3 |
| Frontend | Vanilla JavaScript and CSS, Chart.js | n/a |
| Fonts | Geist, Geist Mono, Instrument Serif (Google Fonts) | n/a |
| Widget build | terser, javascript-obfuscator | 5.46.0, 4.2.2 |
| Tests | pytest, Jest, Playwright | 9.2.0, 29.7.0 |
| Hosting | Any Python server (live on a VPS with nginx, deployed by GitHub Actions), or Vercel (Python function, CDN, Cron) | n/a |

## 12. Integrations

| Service | Used for | Notes |
| --- | --- | --- |
| Groq (api.groq.com) | Writing every bot answer | Key in GROQ_API_KEY, model in LLM_MODEL. Called only from the server. Free tier limits quick repeated calls. |
| OpenRouter (openrouter.ai) | Optional, the same model from another provider | Used when LLM_PROVIDER=openrouter; key in OPENROUTER_API_KEY. |
| Neon PostgreSQL | All data: accounts, sites, conversations, handoffs, crawl state; vectors on Vercel | URL in DATABASE_URL. Tables live in the webchat schema; a pooler URL is switched to the direct endpoint. |
| Hugging Face model hub | Downloading the all-MiniLM-L6-v2 embedding model once | Cached on the server; on Vercel cached in the function's temp folder. |
| Vercel | Hosting the API, dashboard and widget as one project; daily cron for re-crawls | Set up by vercel.json and api/index.py; cron protected by CRON_SECRET. |
| Owner's website | Source of the knowledge: sitemap and pages | Crawled with a delay between requests; pages blocked by bot protection are reported. |
| Ollama (localhost:11434) | Optional local chat model | Used when LLM_PROVIDER=ollama; nothing leaves the machine. |
| Google Fonts, jsDelivr | Dashboard fonts and Chart.js | Loaded by the browser. |

## 13. Data model

All data lives in PostgreSQL in the webchat schema (16 tables, created on start-up from schema.sql). Times are stored in UTC. Page vectors live in FAISS on disk locally, or in the chunks table with pgvector on Vercel.

### Tables

| Table | Holds | Key fields |
| --- | --- | --- |
| users | Accounts | id, email (unique, any case), name, password_hash, role (admin, user, agent), owner_id, assigned_site_ids, must_change_password, is_active |
| sites | One chatbot per website | site_id, user_id, name, url, status, has_documents, config (appearance, behavior, allowed websites, quick questions), handoff_config, crawl_schedule |
| pages | Crawled pages | url, site_id, title, content preview, chunk_count, metadata, status, last_crawled |
| documents | Uploaded files | doc_id, site_id, filename, file_type, word_count, status (processing, indexed, error), chunks_created, error |
| crawl_jobs | Each crawl run | id, site_id, target_url, status (running, completed, failed), pages_crawled, pages_indexed, errors, trigger |
| crawl_progress | Saved place of a batched crawl (Vercel) | job_id, queue, visited, sitemap_read, pages_crawled, failures, lease_until, lease_token |
| conversations | One visitor session | session_id, site_id, status, priority, tags, unread, visitor_name, visitor_email, satisfaction_rating (1 to 5) |
| messages | Messages in a conversation | message_id, session_id, position, role (user, assistant, system, agent), content, sources, response_time_ms, feedback, qa_pair_id |
| conversation_notes | Agent notes | note_id, session_id, content |
| qa_pairs | Trained answers | id, site_id, question, answer, enabled, use_count, source_session_id |
| handoff_sessions | Requests for a person | handoff_id, session_id, site_id, status (pending, active, resolved, abandoned), reason, ai_summary, ai_conversation, assigned_agent_id |
| handoff_messages | Live chat messages | id, handoff_id, role, content, sender_name |
| long_term_memory | Reserved for memory across sessions | user_id, memory (not used in v1.0) |
| ai_usage | AI answers used per day | key, day, count |
| platform_settings | White-label settings | key, value |
| chunks (pgvector only) | Page and document vectors | url, site_id, content, metadata, embedding vector(384) |

### Relationships

A user owns sites; an agent belongs to an owner (owner_id) and is given sites through assigned_site_ids. A site owns its documents, crawl jobs, conversations, trained answers and handoffs; deleting a site deletes them (cascade) and removes its page records and vectors. A conversation owns its messages and notes. A handoff owns its messages. A crawl job owns at most one crawl_progress row while a batched crawl runs.

## 14. Assumptions and constraints

### Assumptions

- The owner has a PostgreSQL database (a free Neon project works) and a Groq API key with a usage limit set at the provider.
- The owner's website serves its main content as HTML and has a sitemap or internal links to its pages.
- Visitors use a modern browser with JavaScript and localStorage enabled.
- Most questions are in English. The chat model replies in the visitor's language (Roman Urdu was tested), but search is tuned for English.
- Owners and agents read answers they save as trained answers; the bot is told not to invent facts but can still make mistakes.

### Constraints

- The crawler does not run JavaScript, so content that only appears in the browser is not read.
- Some websites block crawlers with bot protection (HTTP 403 or 429); those pages cannot be indexed.
- Answers reflect the last crawl; prices or stock changed since then stay old until the next re-crawl.
- Only up to the page limit (at most 1,000) is indexed, so a very large store is covered in part.
- Chat memory is short-term: the last 4 messages of the current session, up to 350 characters each.
- On Vercel: the first request after a cold start can take 30 to 50 seconds, live chat uses polling, re-crawls run once a day (Hobby plan), and a long crawl takes several batches.
- With the default limit of 5, the whole app gives 5 AI answers a day; raise AI_DAILY_LIMIT for real use.
- A website address belongs to the first account that adds it; ownership of the website is not checked.
- Groq's free tier limits quick repeated calls; a visitor may need to wait and retry.
- The original project's MIT LICENSE file is kept with its copyright line, and a LedgerGeeks line is added under it.

### Fixes made to the original project

| # | Problem in the original | Fix |
| --- | --- | --- |
| 1 | .env.example contained a real MongoDB Atlas login and password. | Replaced with placeholders; secrets live only in .env, which git ignores. |
| 2 | There was no LICENSE file, although the README said MIT. | Added the MIT LICENSE with the original copyright line and a LedgerGeeks line. |
| 3 | The app needed MongoDB and a local Ollama model. | Rewritten on PostgreSQL (Neon) with plain SQL: 16 tables with keys, indexes and cascade delete. Groq is the default chat model. |
| 4 | The LLM_PROVIDER setting was ignored and the code always called Ollama; a fresh install broke the Ollama import. | The provider setting is used, and the Ollama import works again. |
| 5 | On a shared Neon database, WebChat's users table clashed with another project's tables. | All tables live in their own webchat schema, set on every connection. |
| 6 | The Groq model llama-3.3-70b-versatile was no longer available, so chat returned 500. | Default model changed to openai/gpt-oss-120b, with a clear error if a model is retired. |
| 7 | Uploaded documents were never used in answers. | Answers search the site's pages and its uploaded files. |
| 8 | Search took the closest matches from all sites, so one site's content crowded out another's. | Search is limited to the asking site's own content. |
| 9 | Deleting a site or a document left its content in the index; a re-crawl doubled content or deleted another site's copy of a shared page. | Deletes remove the vectors; a re-crawl replaces only that site's content. |
| 10 | Per-site Behavior settings were saved but never used, and temperature 0 became 0.7. | Instructions, temperature and answer length apply to every answer; a new site uses 0.3, as the dashboard shows. |
| 11 | Streaming chat skipped trained answers. | Both chat modes check trained answers first. |
| 12 | Analytics, admin and clear-all routes were open without a login, and the login page showed the admin password. | All need a signed-in user, each user sees only their own sites, and the password is no longer shown. |
| 13 | Password strength rules were switched off. | Weak passwords are refused. |
| 14 | A widget branding link could carry a script that stole the admin's token on the chat page. | Only http and https links are allowed; anything else shows as plain text. |
| 15 | Scheduled crawls and "Crawl now" always crashed, a site never became ready, and the scheduler overwrote the whole schedule. | Crawls run and finish, the site turns ready, and only changed schedule values are saved. |
| 16 | The bot did not know most products: it crawled 50 pages by following links only and sent 3 passages to the model. | The crawler reads the sitemap first, gives each section of the site a fair share, ignores tracking parameters, and the model gets 6 passages. |
| 17 | The widget source was decompiled code with one-letter names, and the frontend tests copied the logic instead of testing the real code. | The widget is rewritten in readable code, and the tests import the real widget and dashboard. |
| 18 | There was no sign-up page and the dashboard had three sidebars. | Added /signup; the dashboard has one sidebar with site settings in tabs, and the owner picks the chat button's corner. |
| 19 | Owners without a website, or who could not edit code, had no way to use the bot. | Every site gets a hosted chat page and a QR code. |
| 20 | The widget got 400 Bad Request on any website not in a fixed list. | Public widget routes accept any origin; the dashboard API stays closed to unknown origins. |
| 21 | Anyone who copied the embed code could use the chatbot on their own website. | The owner lists allowed websites; other websites are refused. |
| 22 | Browsers kept running an old widget for hours, and an integrity hash in the embed code broke the widget after each update. | Static files are sent with no-cache, and the embed code no longer pins a hash. |
| 23 | An agent's reply showed three times in the widget when the database answered slowly. | Only one poll runs at a time and each message is shown once by its ID. Covered by a test. |
| 24 | Handoff used polling only, the agent was alerted only on the Handoffs page, and a visitor who reloaded lost the chat. | Real-time WebSockets with LISTEN/NOTIFY, alerts on every page, and the chat survives a reload. |
| 25 | Times in the dashboard showed 5 hours early. | Server times are read as UTC and shown in local time in 13 places. |
| 26 | Loading conversations for a date range crashed the server. | Dates are converted to UTC, and the range uses the user's local days. Covered by tests. |
| 27 | An allowed entry such as localhost:4200 was saved without its port, so every localhost project could chat. | Allowed websites match host and port. Covered by regression tests. |
| 28 | The dashboard scrolled sideways on tablets and phones. | Tabs, tables and forms wrap; no horizontal scroll from 390 px to 1440 px. |
| 29 | A Security tab saved settings that were never applied, and a 740-line hidden panel was never shown. | Removed both, along with the Triggers and Leads tabs, to keep the dashboard simple. |
| 30 | The analytics chart left out today, 90D showed 30 days and "Active sites" always showed 0. | All three show the right values. |
| 31 | The app could not run on Vercel: FAISS needed a disk, PyTorch was too large, a crawl ran 30 to 40 minutes and WebSockets were not kept open. | pgvector in Neon, fastembed, crawls as batches with a lease, Vercel Cron for re-crawls, and polling for handoff. |
| 32 | Old branding (the original product name and the original author's sponsor link), dead routes and README links, and a committed index file. | Rebranded to WebChat everywhere except LICENSE; dead links and the index file removed. |
| 33 | Without signing in, anyone could read and delete visitor chats, delete pages and start crawls; a signed-in user could change another owner's trained answers and crawls. | Only the admin or the site's owner can. Covered by tests for every route. |
| 34 | "Save Changes" in Behavior did nothing, and saving Appearance put the Behavior settings back to defaults. | Both tabs save, and each save changes only its own settings. |
| 35 | Markdown and old Word files failed, a PowerPoint file could crash the server, an empty file counted as uploaded, and a chatbot from documents only could not be created. | PDF, .docx, text, Markdown, CSV and HTML work; other files are refused with the reason; documents-only chatbots work. |
| 36 | The widget showed the answer only when it was complete, and bold words with ** signs. | The answer appears as it is written, and key words are bold. |
| 37 | Trained answers, empty questions and unknown site IDs used up the daily AI limit. | Only a question that reaches the AI counts. |
| 38 | A deleted site still answered, and its page records stayed. | Its chat, trained answers, pages and schedule are removed, also when it is deleted during a crawl. |
| 39 | A visitor could wait minutes for an answer and then get an error. | The model is loaded at start-up, old database connections are closed in time, and after 60 seconds the visitor is asked to try again. |
| 40 | Sessions lasted 7 days, the page limit was not checked, a wrong custom schedule was saved, weekly crawls ran on Monday instead of Sunday, and a wrong visitor email was accepted. | Sessions last 24 hours; page limits, schedules and emails are checked; schedules run on the day shown, in UTC. |
| 41 | "Re-crawl" left a site on "Failed", and the numbers at the top changed only after a reload. | One "Crawl now" with a page count; status, pages and indexed update on their own. |
| 42 | Product renamed and redesigned. | Now called WebChat, with a minimal look: white pages, black actions, one orange accent, a new landing animation and a SaaS-style dashboard. No features were added or removed. |

## 15. Risks and mitigations

| Risk | Impact | Mitigation |
| --- | --- | --- |
| The bot gives a wrong answer | A visitor acts on false information | Answers only from site content, with source links; trained answers for key questions; "Person" is always one tap away |
| An API key or database URL leaks | Someone else's usage is billed to the owner, or data is exposed | Secrets only in .env or Vercel variables; .env ignored by git; usage limit at Groq |
| Another website uses the embed code | AI costs and answers on a site the owner does not control | Allowed websites by host and port; HTTP 403 for others; chat rate limit of 20 per minute per IP; a daily limit on AI answers |
| Content changes after the crawl | Old prices or policies in answers | Scheduled re-crawls (daily, weekly, monthly) and "Crawl now" |
| A website blocks the crawler or needs JavaScript | Few or no pages indexed | The crawl shows a clear reason; the owner uploads documents or writes trained answers instead |
| Groq is slow, rate-limited or retires the model | Chat fails or slows down | Readable error; model set by LLM_MODEL without a code change; OpenAI or Ollama as alternatives |
| A Vercel batch stops mid-crawl | Crawl stuck in "running" | Progress saved every 10 pages; a lease token stops two batches at once; dashboard and cron resume stalled crawls; after 3 failures the crawl is marked failed |
| A handoff ID is guessed | A stranger reads a live chat | IDs are random; the visitor socket checks the visitor's session; the agent side needs a JWT. Upgrade: longer IDs and a session check on every visitor route |
| Neon cold start after idle time | Slow first answer or slow polls | One poll at a time, deduplicated messages, automatic reconnects |
| Someone adds a website they do not own | The real owner cannot add it | The admin can remove the site; an ownership check is on the roadmap |
| Visitor questions in Urdu or Roman Urdu | Weaker search results | The chat model replies in the visitor's language; a multilingual embedding model is on the roadmap |

## 16. Future roadmap

1. Crawl pages that need JavaScript with a headless browser.
2. A multilingual embedding model for Urdu and other languages.
3. Long-term visitor memory across sessions, using the reserved table.
4. WhatsApp and email as chat channels next to the widget.
5. Lead capture and pop-up triggers rebuilt as optional add-ons.
6. Usage plans and billing per site.
7. A mobile app or push notifications for support agents.
8. Answer quality reports: unanswered questions and low-rated answers turned into trained answers.
9. A WordPress plugin that installs the widget with the site ID only.
10. Proof of website ownership, for example a meta tag or DNS record.
11. Password reset by email.

## 17. Glossary

| Term | Meaning |
| --- | --- |
| Crawl | Reading a website page by page and keeping each page's main text. The crawler is plain code, not AI. |
| Sitemap | A file a website publishes that lists its pages, read before following links. |
| Chunk | A piece of a page or document, about 1,000 characters, that search works on. |
| Embedding | A list of 384 numbers that stands for a chunk's meaning; similar meanings give close numbers. |
| Vector store | The index that holds the embeddings and finds the closest ones to a question (FAISS or pgvector). |
| RAG | Retrieval-augmented generation: find the right passages first, then let the chat model answer from them. |
| LLM | Large language model, the AI that writes the answer (openai/gpt-oss-120b by default). |
| Trained answer | A question and an exact answer written by the owner, sent as-is when a visitor asks something close. |
| Handoff | Passing a chat from the bot to a person on the team. |
| Widget | The chat button and window added to a website with one script tag. |
| Allowed websites | The list of websites where a site's chatbot may answer. |
| WebSocket | A connection that stays open so messages arrive instantly in both directions. |
| Polling | Asking the server for new messages every few seconds. |
| LISTEN/NOTIFY | A PostgreSQL feature that tells every server process about a new message at once. |
| Batch crawl | On Vercel, a crawl split into runs of about 3 minutes that save their place and start the next run. |
| Cron | A job that runs on a schedule, here the daily re-crawl check. |
| JWT | JSON Web Token: the signed pass the dashboard sends to prove who is signed in. |
| Neon | A hosted PostgreSQL service with a free tier. |
| Cold start | The delay when a serverless function starts after being idle. |
| Environment variable | A setting stored outside the code, such as an API key, so it is not committed to the repository. |
