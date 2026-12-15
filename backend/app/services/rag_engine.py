"""
RAG Engine with all best practices:
- Hybrid search (semantic + keyword)
- Query rewriting
- Document grading
- Conversation memory
- Structured output
- Source citations
- Q&A pair matching for trained responses
"""
import asyncio
import re
import time
from typing import AsyncGenerator, Awaitable, Callable, Dict, List, Optional, Tuple, Union
from datetime import datetime
from fastapi import HTTPException
from langchain_core.documents import Document
from loguru import logger
import numpy as np

from app.config import settings
from app.database import get_database, get_vector_store
from app.services.llm import get_llm_service
from app.models.schemas import ChatResponse, SiteBehaviorConfig, SourceDocument


def _truncate_text(text: str, max_chars: int) -> str:
    if max_chars <= 0 or not text or len(text) <= max_chars:
        return text or ""
    return text[: max_chars - 1].rstrip() + "…"


class RAGEngine:
    """RAG Engine with production-ready features."""
    
    QA_MATCH_THRESHOLD = 0.85  # Confidence threshold for using Q&A pair directly
    
    def __init__(self):
        self.llm = get_llm_service()
        self.vector_store = get_vector_store()
        self._qa_cache: Dict[str, List[Dict]] = {}  # Cache Q&A pairs by site_id
        self._qa_embeddings_cache: Dict[str, List[Tuple[str, List[float]]]] = {}  # Cache Q&A embeddings
    
    async def _check_qa_match(
        self,
        query: str,
        site_id: str
    ) -> Optional[Tuple[Dict, float]]:
        """
        Check if there's a matching Q&A pair for the query.
        Returns the best matching Q&A pair and its similarity score if above threshold.
        """
        if not site_id:
            return None
        
        db = await get_database()
        
        # Get Q&A pairs (use cache if available)
        if site_id not in self._qa_cache:
            qa_pairs = await db.get_qa_for_rag(site_id)
            self._qa_cache[site_id] = qa_pairs
            # Clear embeddings cache when Q&A pairs change
            self._qa_embeddings_cache.pop(site_id, None)
        
        qa_pairs = self._qa_cache.get(site_id, [])
        
        if not qa_pairs:
            return None
        
        try:
            # Get embeddings for Q&A questions if not cached
            if site_id not in self._qa_embeddings_cache:
                embeddings_model = self.vector_store.embeddings
                qa_embeddings = []
                
                for qa in qa_pairs:
                    question = qa.get("question", "")
                    embedding = await asyncio.to_thread(embeddings_model.embed_query, question)
                    qa_embeddings.append((qa["id"], embedding))
                
                self._qa_embeddings_cache[site_id] = qa_embeddings
            
            qa_embeddings = self._qa_embeddings_cache.get(site_id, [])
            
            if not qa_embeddings:
                return None
            
            # Get query embedding
            embeddings_model = self.vector_store.embeddings
            # In a thread: the embedding model must not stall other requests
            query_embedding = await asyncio.to_thread(embeddings_model.embed_query, query)
            query_embedding = np.array(query_embedding)
            
            # Find best matching Q&A pair using cosine similarity
            best_match = None
            best_score = 0.0
            
            for qa_id, qa_emb in qa_embeddings:
                qa_emb_array = np.array(qa_emb)
                
                # Cosine similarity
                dot_product = np.dot(query_embedding, qa_emb_array)
                norm_product = np.linalg.norm(query_embedding) * np.linalg.norm(qa_emb_array)
                
                if norm_product > 0:
                    similarity = dot_product / norm_product
                else:
                    similarity = 0.0
                
                if similarity > best_score:
                    best_score = similarity
                    best_match = next((qa for qa in qa_pairs if qa["id"] == qa_id), None)
            
            if best_match and best_score >= self.QA_MATCH_THRESHOLD:
                logger.info(f"Q&A match found: '{best_match['question'][:50]}...' with score {best_score:.3f}")
                return best_match, best_score
            
            return None
            
        except Exception as e:
            logger.warning(f"Q&A matching error: {e}")
            return None
    
    def invalidate_qa_cache(self, site_id: str = None):
        """Invalidate Q&A cache for a site or all sites."""
        if site_id:
            self._qa_cache.pop(site_id, None)
            self._qa_embeddings_cache.pop(site_id, None)
        else:
            self._qa_cache.clear()
            self._qa_embeddings_cache.clear()
    
    async def _site_context(self, db, site_id: Optional[str]) -> Dict:
        """Site URL, display name and the owner's behaviour settings for a chat."""
        context = {"site_id": site_id, "site_url": None, "site_name": None, "behavior": {}}
        if not site_id:
            return context
        site = await db.get_site(site_id)
        if site:
            url = (site.get("url") or "").rstrip("/")
            context["site_url"] = url or None
            context["site_name"] = site.get("name") or url.replace("https://", "").replace("http://", "")
            # Start from the same defaults the dashboard shows (GET /config returns
            # SiteBehaviorConfig defaults), so an unsaved site behaves as displayed
            stored = (site.get("config") or {}).get("behavior") or {}
            context["behavior"] = {**SiteBehaviorConfig().model_dump(), **stored}
        return context

    async def chat(
        self,
        message: str,
        session_id: str,
        user_id: str = None,
        site_id: str = None,
        stream: bool = False,
        before_ai: Optional[Callable[[], Awaitable[None]]] = None,
    ) -> ChatResponse:
        """
        Process a chat message and generate a response.
        
        Args:
            message: User's message
            session_id: Conversation session ID
            user_id: Optional user ID for long-term memory
            site_id: Optional site ID to filter documents
            stream: Whether to stream the response
            before_ai: Awaited just before the AI is called (the daily limit); trained answers skip it
        
        Returns:
            ChatResponse with answer, sources, and suggestions
        """
        db = await get_database()
        
        started = time.monotonic()
        site = await self._site_context(db, site_id)

        try:
            # 1–3. Overlap I/O: history + Q&A match, and optionally vector retrieval (speculative prefetch).
            rewritten_query = message
            prefetch = getattr(settings, "CHAT_SPECULATIVE_PREFETCH", True)

            if prefetch:
                history, qa_match, retrieved_docs = await asyncio.gather(
                    db.get_conversation_history(session_id),
                    self._check_qa_match(rewritten_query, site_id),
                    self._retrieve_documents(rewritten_query, site_id=site_id, site_url=site["site_url"]),
                )
            else:
                history, qa_match = await asyncio.gather(
                    db.get_conversation_history(session_id),
                    self._check_qa_match(rewritten_query, site_id),
                )
                retrieved_docs = None

            if qa_match:
                qa_pair, qa_score = qa_match
                logger.info(f"Using Q&A pair response (score: {qa_score:.3f})")
                
                # Use Q&A pair directly
                answer = qa_pair["answer"]
                sources = [SourceDocument(
                    url=f"qa://{qa_pair['id']}",
                    title="Trained Q&A Response",
                    content_preview=qa_pair["question"][:200],
                    relevance_score=qa_score
                )]
                confidence = min(0.98, qa_score + 0.05)
                
                # Increment Q&A use count
                await db.increment_qa_use_count(qa_pair["id"])
                
                # Follow-up suggestions are disabled to avoid an extra LLM call.
                follow_ups = []
                
                # Save messages to history
                await db.save_message(
                    session_id=session_id,
                    role="user",
                    content=message,
                    site_id=site_id
                )
                await db.save_message(
                    session_id=session_id,
                    role="assistant",
                    content=answer,
                    sources=[s.dict() for s in sources],
                    site_id=site_id
                )
                
                return ChatResponse(
                    answer=answer,
                    sources=sources,
                    confidence=confidence,
                    follow_up_questions=follow_ups,
                    session_id=session_id
                )
            
            # 4. No Q&A match - use prefetched retrieval or fetch now
            if retrieved_docs is None:
                retrieved_docs = await self._retrieve_documents(rewritten_query, site_id=site_id, site_url=site["site_url"])
            
            # 5. Grade documents for relevance
            relevant_docs = await self._grade_documents(rewritten_query, retrieved_docs)
            
            # 6. Build context from relevant docs
            context, sources = self._build_context(relevant_docs)
            
            # 7. Generate response
            if before_ai:
                await before_ai()
            looked_up = time.monotonic()
            answer = await self._generate_response(
                question=message,
                context=context,
                history=history,
                user_id=user_id,
                site_name=site["site_name"],
                behavior=site["behavior"],
            )
            self._log_timing(started, looked_up)
            
            # 8. Follow-up suggestions are disabled to avoid an extra LLM call.
            follow_ups = []
            
            # 9. Calculate confidence
            confidence = self._calculate_confidence(relevant_docs)
            
            # 10. Save messages to history
            await db.save_message(
                session_id=session_id,
                role="user",
                content=message,
                site_id=site_id
            )
            await db.save_message(
                session_id=session_id,
                role="assistant",
                content=answer,
                sources=[s.dict() for s in sources],
                site_id=site_id
            )
            
            return ChatResponse(
                answer=answer,
                sources=sources,
                confidence=confidence,
                follow_up_questions=follow_ups,
                session_id=session_id
            )
            
        except HTTPException:  # the daily limit: not an error of ours
            raise
        except Exception as e:
            logger.error(f"RAG engine error: {e!r}")
            raise
    
    async def chat_stream(
        self,
        message: str,
        session_id: str,
        user_id: str = None,
        site_id: str = None,
        before_ai: Optional[Callable[[], Awaitable[None]]] = None,
    ) -> AsyncGenerator[Union[str, ChatResponse], None]:
        """Stream a chat answer: pieces of text, then the finished ChatResponse (answer, sources, confidence).

        Trained Q&A answers are used here exactly as in chat(), and skip ``before_ai`` (the daily limit).
        """
        db = await get_database()
        started = time.monotonic()
        site = await self._site_context(db, site_id)

        try:
            history, qa_match, retrieved_docs = await asyncio.gather(
                db.get_conversation_history(session_id),
                self._check_qa_match(message, site_id),
                self._retrieve_documents(message, site_id=site_id, site_url=site["site_url"]),
            )

            if qa_match:
                qa_pair, qa_score = qa_match
                answer = qa_pair["answer"]
                await db.increment_qa_use_count(qa_pair["id"])
                yield answer
                await db.save_message(session_id, "user", message, site_id=site_id)
                qa_source = SourceDocument(
                    url=f"qa://{qa_pair['id']}",
                    title="Trained Q&A Response",
                    content_preview=qa_pair["question"][:200],
                    relevance_score=qa_score,
                )
                await db.save_message(
                    session_id, "assistant", answer, sources=[qa_source.dict()], site_id=site_id,
                )
                yield ChatResponse(
                    answer=answer, sources=[qa_source], confidence=min(0.98, qa_score + 0.05), session_id=session_id,
                )
                return

            relevant_docs = await self._grade_documents(message, retrieved_docs)
            context, sources = self._build_context(relevant_docs)

            prompt = self._build_prompt(message, context, history)
            system_prompt = self._get_system_prompt(site["site_name"], site["behavior"].get("system_prompt"))
            temperature, max_tokens = self._generation_settings(site["behavior"])

            if before_ai:
                await before_ai()
            looked_up = time.monotonic()
            full_response = ""
            async for chunk in self.llm.generate_stream(
                prompt,
                system_prompt,
                temperature=temperature,
                max_tokens=max_tokens,
            ):
                full_response += chunk
                yield chunk
            self._log_timing(started, looked_up)

            await db.save_message(session_id, "user", message, site_id=site_id)
            await db.save_message(
                session_id,
                "assistant",
                full_response,
                sources=[src.dict() for src in sources],
                site_id=site_id,
            )
            yield ChatResponse(
                answer=full_response,
                sources=sources,
                confidence=self._calculate_confidence(relevant_docs),
                session_id=session_id,
            )

        except HTTPException:  # the daily limit: not an error of ours
            raise
        except Exception as e:
            logger.error(f"Streaming error: {e!r}")
            raise

    @staticmethod
    def _log_timing(started: float, looked_up: float) -> None:
        """Where a slow answer spent its time: finding the passages, or waiting for the AI."""
        logger.info(
            f"Chat timing: lookup {looked_up - started:.1f}s, AI {time.monotonic() - looked_up:.1f}s"
        )

    async def _rewrite_query(
        self,
        query: str,
        history: List[Dict]
    ) -> str:
        """Rewrite query with conversation context."""
        if not history:
            return query
        
        # Format history
        history_text = "\n".join([
            f"{m['role'].title()}: {m['content'][:200]}"
            for m in history[-4:]  # Last 4 messages
        ])
        
        prompt = f"""Given the conversation history and the user's new question, rewrite the question to be a standalone search query that captures the full context.

Conversation history:
{history_text}

New question: {query}

Rewritten search query (just the query, no explanation):"""
        
        try:
            rewritten = await self.llm.generate(
                prompt,
                temperature=0.3,
                max_tokens=150
            )
            return rewritten.strip() or query
        except Exception as e:
            logger.warning(f"Query rewriting failed: {e}")
            return query
    
    async def _retrieve_documents(
        self,
        query: str,
        k: int = None,
        site_id: str = None,
        site_url: str = None,
    ) -> List[Tuple[Document, float]]:
        """Top-k chunks for this site: its crawled pages and its uploaded documents.

        Runs in a thread pool so it can overlap database I/O.
        """
        k_val = k or settings.RETRIEVAL_K
        vs = self.vector_store

        def _sync_retrieve() -> List[Tuple[Document, float]]:
            results = vs.search_site(query, k=k_val, site_id=site_id, site_url=site_url)
            results.sort(key=lambda x: x[1])
            return results[:k_val]

        return await asyncio.to_thread(_sync_retrieve)

    async def _grade_documents(
        self,
        query: str,
        docs: List[Tuple[Document, float]]
    ) -> List[Tuple[Document, float]]:
        """Grade documents for relevance."""
        if not docs:
            return []
        
        graded = []
        
        for doc, score in docs:
            # Simple relevance check based on score threshold
            # Lower score = more relevant for Chroma
            if score < 1.5:  # Threshold
                graded.append((doc, score))
            else:
                # Check if any query terms appear in document
                query_terms = set(query.lower().split())
                doc_text = doc.page_content.lower()
                
                overlap = sum(1 for term in query_terms if term in doc_text)
                if overlap >= len(query_terms) * 0.3:  # 30% overlap
                    graded.append((doc, score))
        
        return graded
    
    def _build_context(
        self,
        docs: List[Tuple[Document, float]]
    ) -> Tuple[str, List[SourceDocument]]:
        """Build context string and source list from documents."""
        if not docs:
            return "", []
        
        context_parts = []
        sources = []
        seen_urls = set()
        
        chunk_limit = getattr(settings, "RAG_CONTEXT_CHUNK_MAX_CHARS", 900)
        for doc, score in docs:
            body = _truncate_text(doc.page_content, chunk_limit)
            # Add to context
            context_parts.append(f"[Source: {doc.metadata.get('title', 'Unknown')}]\n{body}")
            
            # Add to sources (deduplicate by URL)
            url = doc.metadata.get("url", "")
            if url and url not in seen_urls:
                seen_urls.add(url)
                sources.append(SourceDocument(
                    url=url,
                    title=doc.metadata.get("title", "Unknown"),
                    content_preview=doc.page_content[:200] + "...",
                    relevance_score=max(0, min(1, 1 - score / 2))  # Normalize score
                ))
        
        context = "\n\n---\n\n".join(context_parts)
        return context, sources
    
    DEFAULT_BEHAVIOR_PROMPT = "You are a helpful assistant. Answer questions based on the provided context."

    def _get_system_prompt(self, site_name: str = None, custom_prompt: str = None) -> str:
        """System prompt: fixed grounding rules plus the site owner's own instructions."""
        site_desc = site_name if site_name else "this website"
        prompt = (
            f"You are a helpful assistant for {site_desc}. "
            "Answer only from the reference information you are given and the conversation so far; "
            "never invent prices, times, policies or other facts. "
            "Answer in plain language; default to a short reply (a few sentences) unless the user asks for steps, a list, or depth. "
            "Never say phrases like \"based on the context\" or \"according to the provided information\". "
            "If you lack information, say you're not sure. Use short paragraphs; bullets for lists."
        )
        custom = (custom_prompt or "").strip()
        if custom and custom != self.DEFAULT_BEHAVIOR_PROMPT:
            prompt += f"\n\nInstructions from the site owner:\n{custom}"
        return prompt

    @staticmethod
    def _generation_settings(behavior: Dict) -> Tuple[float, int]:
        """Temperature and max tokens from the site's Behavior settings, else the server defaults."""
        temperature = behavior.get("temperature")
        max_tokens = behavior.get("max_tokens")
        return (
            float(temperature) if temperature is not None else settings.LLM_TEMPERATURE,
            int(max_tokens) if max_tokens else settings.LLM_MAX_TOKENS,
        )

    def _build_prompt(
        self,
        question: str,
        context: str,
        history: List[Dict]
    ) -> str:
        """Build the full prompt with context and history."""
        # Format history
        history_text = ""
        if history:
            hmax = getattr(settings, "CHAT_HISTORY_MAX_MESSAGES", 4)
            cmax = getattr(settings, "CHAT_HISTORY_MESSAGE_MAX_CHARS", 350)
            history_text = "\n".join([
                f"{m['role'].title()}: {_truncate_text(m.get('content', '') or '', cmax)}"
                for m in history[-hmax:]
            ])
            history_text = f"Previous conversation:\n{history_text}\n\n"
        
        prompt = f"""{history_text}[Reference Information]
{context if context else "No specific information available."}

[User's Question]
{question}

[Instructions]
Answer the user's question naturally and conversationally. Be brief by default; expand only if the question requires it. Do NOT mention "context", "provided information", or "knowledge base" in your response. Just answer as if you naturally know about this website."""
        
        return prompt
    
    async def _generate_response(
        self,
        question: str,
        context: str,
        history: List[Dict],
        user_id: str = None,
        site_name: str = None,
        behavior: Optional[Dict] = None,
    ) -> str:
        """Generate the response using the LLM."""
        behavior = behavior or {}
        prompt = self._build_prompt(question, context, history)
        system_prompt = self._get_system_prompt(site_name, behavior.get("system_prompt"))
        temperature, max_tokens = self._generation_settings(behavior)
        
        # Add user-specific context if available
        if user_id:
            db = await get_database()
            user_memory = await db.get_user_memory(user_id)
            if user_memory:
                system_prompt += f"\n\nUser preferences: {user_memory}"
        
        response = await self.llm.generate(
            prompt,
            system_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        return response.strip()
    
    async def _generate_follow_ups(
        self,
        question: str,
        answer: str
    ) -> List[str]:
        """Generate follow-up question suggestions."""
        prompt = f"""Based on this Q&A, suggest 2-3 natural follow-up questions the user might ask.

Question: {question}
Answer: {answer[:500]}

Return only the questions, one per line, no numbering:"""
        
        try:
            response = await self.llm.generate(
                prompt,
                temperature=0.7,
                max_tokens=200
            )
            
            # Parse questions
            lines = response.strip().split("\n")
            questions = [
                line.strip().strip("-").strip("•").strip()
                for line in lines
                if line.strip() and "?" in line
            ][:3]
            
            return questions
        except Exception as e:
            logger.warning(f"Follow-up generation failed: {e}")
            return []
    
    def _calculate_confidence(
        self,
        docs: List[Tuple[Document, float]]
    ) -> float:
        """Calculate confidence score based on document relevance."""
        if not docs:
            return 0.3  # Low confidence with no sources
        
        # Average normalized scores
        scores = [max(0, min(1, 1 - score / 2)) for _, score in docs]
        avg_score = sum(scores) / len(scores)
        
        # Boost confidence if we have multiple sources
        source_bonus = min(0.2, len(docs) * 0.05)
        
        return min(0.95, avg_score + source_bonus)


# Singleton instance
_rag_engine: Optional[RAGEngine] = None


def get_rag_engine() -> RAGEngine:
    """Get or create RAGEngine instance."""
    global _rag_engine
    if _rag_engine is None:
        _rag_engine = RAGEngine()
    return _rag_engine
