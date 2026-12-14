from __future__ import annotations

import threading
import time
from urllib.parse import urlparse
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from ai_core import vale
from auth import create_access_token, verify_token
from database import check_database, create_user, login_user
from media import MediaError, MediaOrchestrator
from vale_connector import VALEConnector

try:
    from search_engine import storage as search_storage
except Exception as error:  # VALE must still start if the news search cannot load
    print("SEARCH ENGINE NOT LOADED:", type(error).__name__, error)
    search_storage = None

try:
    from search_engine import research_queue
except Exception as error:
    print("RESEARCH QUEUE NOT LOADED:", type(error).__name__, error, flush=True)
    research_queue = None

try:
    from search_engine import wave_runner, source_state
except Exception as error:
    print("WAVE RUNNER NOT LOADED:", type(error).__name__, error, flush=True)
    wave_runner = None
    source_state = None

app = FastAPI(title="VALE AI Core", version="1.3")
media_orchestrator = MediaOrchestrator()
connector = VALEConnector()
security = HTTPBearer(auto_error=True)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


# Storage Command Center is a separate, authenticated router. Existing VALE routes remain unchanged.
try:
    from search_engine.storage_api import router as storage_router
    app.include_router(storage_router)
except Exception as error:
    print("STORAGE COMMAND CENTER NOT LOADED:", type(error).__name__, error, flush=True)

try:
    from search_engine.ai_hosting_api import router as ai_hosting_router
    app.include_router(ai_hosting_router)
except Exception as error:
    print("AI MODEL HOSTING NOT LOADED:", type(error).__name__, error, flush=True)


# One lightweight worker per app process. Jobs themselves live in the database,
# so queued work survives restarts when DATABASE_URL points to persistent Postgres.
_worker_stop = threading.Event()
_worker_thread: threading.Thread | None = None


def _result_list(raw):
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for key in ("results", "items", "data"):
            value = raw.get(key)
            if isinstance(value, list):
                return value
    return []


def _process_research_job(job: dict) -> dict:
    if job.get("job_type") != "web_search_save":
        raise ValueError(f"Unsupported research job type: {job.get('job_type')}")
    if search_storage is None:
        raise RuntimeError("Research storage is not ready.")

    payload = job.get("payload") or {}
    query = str(payload.get("query") or "").strip()
    if not query:
        raise ValueError("Research job has no query.")
    requested = max(1, min(int(payload.get("num_results", 5)), 20))
    market = str(payload.get("market") or "general")[:100]
    raw_results = connector.search_web(query, requested)
    results = _result_list(raw_results)
    saved = duplicates = skipped = 0

    for index, item in enumerate(results, start=1):
        if not isinstance(item, dict):
            skipped += 1
            research_queue.update_checkpoint(job["id"], {
                "stage": "saving_results", "processed": index,
                "total_results": len(results), "saved": saved,
                "duplicates": duplicates, "skipped": skipped,
            })
            continue
        url = str(item.get("url") or item.get("link") or item.get("href") or "").strip()
        if not url.startswith(("https://", "http://")):
            skipped += 1
            continue
        title = str(item.get("title") or item.get("name") or "")[:300]
        body = str(item.get("body") or item.get("text") or item.get("snippet") or item.get("summary") or item.get("description") or "")[:600]
        published_at = str(item.get("published_at") or item.get("published_date") or item.get("date") or "")
        parsed = urlparse(url)
        source = str(item.get("source") or item.get("source_name") or parsed.netloc)[:150]
        already = search_storage.exists(url)
        did_save = search_storage.save_document(
            url=url, title=title, body=body, source=source,
            market=market, published_at=published_at,
        )
        if did_save:
            saved += 1
        elif already or search_storage.exists(url):
            duplicates += 1
        else:
            raise RuntimeError("Research storage rejected a result; check storage shelf capacity and connectivity.")
        research_queue.update_checkpoint(job["id"], {
            "stage": "saving_results", "processed": index,
            "total_results": len(results), "saved": saved,
            "duplicates": duplicates, "skipped": skipped,
        })

    return {
        "query": query,
        "provider_result_count": len(results),
        "saved": saved,
        "duplicates": duplicates,
        "skipped": skipped,
        "record_count": search_storage.count(),
    }


def _research_worker_loop():
    initialized = False
    while not _worker_stop.is_set():
        if not initialized:
            try:
                research_queue.init_queue()
                recovered = research_queue.recover_stale_jobs()
                if recovered:
                    print(f"RESEARCH QUEUE: recovered {recovered} stale job(s)", flush=True)
                initialized = True
            except Exception as error:
                print("RESEARCH QUEUE INIT ERROR:", type(error).__name__, str(error), flush=True)
                _worker_stop.wait(10)
                continue
        try:
            job = research_queue.claim_next_job()
            if job is None:
                _worker_stop.wait(5)
                continue
            try:
                result = _process_research_job(job)
                research_queue.complete_job(job["id"], result)
                print(f"RESEARCH QUEUE: job {job['id']} completed", flush=True)
            except Exception as error:
                updated = research_queue.fail_job(job["id"], f"{type(error).__name__}: {error}")
                status = updated.get("status") if updated else "unknown"
                print(f"RESEARCH QUEUE: job {job['id']} {status} ({type(error).__name__})", flush=True)
        except Exception as error:
            print("RESEARCH QUEUE WORKER ERROR:", type(error).__name__, str(error), flush=True)
            _worker_stop.wait(5)


@app.on_event("startup")
def start_research_worker():
    global _worker_thread
    _worker_stop.clear()
    if research_queue is None:
        print("RESEARCH QUEUE: worker disabled because module did not load", flush=True)
        return
    if _worker_thread is None or not _worker_thread.is_alive():
        _worker_thread = threading.Thread(target=_research_worker_loop, name="vale-research-worker", daemon=True)
        _worker_thread.start()


@app.on_event("shutdown")
def stop_research_worker():
    _worker_stop.set()


_wake_crawl_stop = threading.Event()
_wake_crawl_thread: threading.Thread | None = None


def _wake_crawl_loop():
    """
    Batch 7's "wake-up crawler": while this server happens to be awake
    (someone is actively using it), quietly check a few sources that are
    due for a re-check, on top of whatever the scheduled wave.yml GitHub
    Action already does every 6 hours regardless of whether anyone is
    using the app. A small limit each pass, so this never competes hard
    with real chat requests for time or network. Does nothing, safely,
    if wave_runner did not load - the scheduled wave still covers
    everything either way.
    """
    while not _wake_crawl_stop.is_set():
        if wave_runner is None:
            _wake_crawl_stop.wait(300)
            continue
        try:
            checked = wave_runner.run(limit=20)
            if checked:
                print(f"WAKE-UP CRAWLER: checked {checked} source(s) while awake", flush=True)
        except Exception as error:
            print("WAKE-UP CRAWLER ERROR:", type(error).__name__, str(error), flush=True)
        _wake_crawl_stop.wait(900)  # rest 15 minutes between passes


@app.on_event("startup")
def start_wake_crawler():
    global _wake_crawl_thread
    _wake_crawl_stop.clear()
    if wave_runner is None:
        print("WAKE-UP CRAWLER: disabled because wave_runner did not load", flush=True)
        return
    if _wake_crawl_thread is None or not _wake_crawl_thread.is_alive():
        _wake_crawl_thread = threading.Thread(target=_wake_crawl_loop, name="vale-wake-crawler", daemon=True)
        _wake_crawl_thread.start()


@app.on_event("shutdown")
def stop_wake_crawler():
    _wake_crawl_stop.set()


class ResearchDocument(BaseModel):
    url: str
    title: str = ""
    body: str = ""
    source: str = ""
    market: str = ""
    published_at: str = ""


class ResearchJobRequest(BaseModel):
    query: str = Field(min_length=2, max_length=500)
    num_results: int = Field(default=5, ge=1, le=20)
    market: str = Field(default="general", max_length=100)
    max_attempts: int = Field(default=3, ge=1, le=10)
    # Optional ISO-8601 schedule time, e.g. 2026-10-20T10:00:00Z.
    run_at: str | None = None


class UserMessage(BaseModel):
    message: str
    conversation_id: str | None = Field(default=None, max_length=80)


class SignupData(BaseModel):
    username: str
    email: str
    password: str


class LoginData(BaseModel):
    username: str
    password: str


def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
) -> str:
    username = verify_token(credentials.credentials)
    if username is None:
        raise HTTPException(status_code=401, detail="Invalid or expired token.")
    return username


@app.get("/", include_in_schema=False)
def home():
    """Serve the bundled VALE frontend; health metadata lives at /health."""
    index_file = Path(__file__).with_name("index.html")
    if index_file.is_file():
        return FileResponse(index_file, media_type="text/html")
    return {
        "system": "VALE AI",
        "status": "Online",
        "version": "1.3",
        "media_system": "available",
        "frontend": "index.html is missing",
    }


@app.get("/health")
def health():
    db = check_database()
    overall = "healthy" if db["status"] == "connected" else "degraded"

    search_engine_summary = {"available": wave_runner is not None and source_state is not None}
    if source_state is not None:
        try:
            search_engine_summary["known_sources"] = len(source_state.known_urls())
            search_engine_summary["due_for_check"] = len(source_state.due_for_check(max_age_hours=6, limit=2000))
        except Exception as error:
            search_engine_summary["error"] = type(error).__name__

    return {
        "status": overall,
        "system": "VALE AI",
        "database": db,
        "media_system": "available",
        "search_engine": search_engine_summary,
    }


@app.get("/run-setup")
def run_setup():
    """
    Starts wikidata_import, api_directory_import and link_finder in the
    background - a phone-friendly alternative to running them in Colab.
    Returns right away; check progress at /setup-status. This can take a
    few minutes in total, mostly because link_finder visits one homepage
    at a time on purpose, to stay polite to each website.
    """
    from search_engine import setup_runner
    result = setup_runner.start()
    result["check_progress_at"] = "/setup-status"
    return result


@app.get("/setup-status")
def setup_status():
    """Progress and, once done, the full result of the latest /run-setup call."""
    from search_engine import setup_runner
    return setup_runner.status()


@app.get("/catalog-stats")
def catalog_stats():
    """
    A quick, honest look at how the source catalog is really growing -
    how many candidate homepages exist, how many are confirmed working
    feeds, and how far that is from the current target. Open this in a
    browser any time; never changes anything.
    """
    from search_engine import catalog_stats
    return catalog_stats.summary()


@app.get("/self-test")
def self_test():
    """
    Batch 5's self-test button. Unlike /health (which only reports what
    is already known), this actively tries a real live search right now
    and reports what happened, in plain words - open this in a browser
    any time to check VALE for yourself, no logs needed.
    """
    try:
        from search_engine import self_test as self_test_module
        return self_test_module.run()
    except Exception as error:
        return {"overall": "needs attention", "error": type(error).__name__}


@app.options("/chat")
def chat_options():
    return {"status": "ok", "route": "/chat", "method": "OPTIONS"}


@app.get("/chat/history")
def chat_history(username: str = Depends(get_current_user)):
    import conversation_store
    try:
        return {"conversations": conversation_store.list_conversations(username)}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Conversation history unavailable: {type(exc).__name__}") from exc


@app.delete("/chat/history")
def chat_history_clear(username: str = Depends(get_current_user)):
    import conversation_store
    try:
        deleted=conversation_store.delete_all_conversations(username)
        return {"success":True,"deleted_conversations":deleted}
    except Exception as exc:
        raise HTTPException(status_code=503,detail="Could not clear conversation history.") from exc


@app.get("/chat/history/{conversation_id}")
def chat_history_detail(conversation_id: str, username: str = Depends(get_current_user)):
    import conversation_store
    try:
        messages = conversation_store.get_conversation(username, conversation_id)
        if messages is None: raise HTTPException(status_code=404, detail="Conversation not found.")
        return {"conversation_id": conversation_id, "messages": messages}
    except HTTPException: raise
    except Exception as exc: raise HTTPException(status_code=503, detail="Could not load conversation history.") from exc


@app.delete("/chat/history/{conversation_id}")
def chat_history_delete(conversation_id: str, username: str = Depends(get_current_user)):
    import conversation_store
    if not conversation_store.delete_conversation(username, conversation_id):
        raise HTTPException(status_code=404, detail="Conversation not found.")
    return {"success": True}


def _conversation_context(username: str, conversation_id: str | None) -> str:
    """Return a bounded recent-turn window for multi-turn model reasoning."""
    if not conversation_id: return ""
    try:
        import conversation_store
        history=conversation_store.get_conversation(username,conversation_id) or []
        lines=[]
        for item in history[-12:]:
            role="USER" if item.get("role")=="user" else "VALE"
            content=str(item.get("content") or "")[:1800]
            if content: lines.append(f"{role}: {content}")
        return "\n".join(lines)
    except Exception as exc:
        print("VALE CONVERSATION CONTEXT WARNING:",type(exc).__name__,flush=True)
        return ""


def _research_context(message: str) -> tuple[str, dict]:
    """Use VALE's stored + live research network; return bounded evidence and diagnostics."""
    try:
        from search_engine import searcher
        report = searcher.search(message, n=5, deadline=7.0, live=True, save=True)
        rows = report.get("results", [])[:5]
        lines=[]
        for item in rows:
            title=str(item.get("title") or "")[:240]
            snippet=str(item.get("snippet") or item.get("body") or "")[:700]
            url=str(item.get("url") or "")[:500]
            if title or snippet: lines.append(f"- {title}\n  {snippet}\n  Source: {url}")
        context="\n".join(lines)
        return context, {"stored_found":report.get("stored_found",0),"live_found":report.get("live_found",0),
                         "saved_new":report.get("saved_new",0),"sources_tried":report.get("sources_tried",0)}
    except Exception as exc:
        print("VALE CHAT RESEARCH WARNING:",type(exc).__name__,flush=True)
        return "", {"available":False,"error":type(exc).__name__}


@app.post("/chat")
def chat(data: UserMessage, request: Request, username: str = Depends(get_current_user)):
    message=(data.message or "").strip()
    if not message: raise HTTPException(status_code=400,detail="Message cannot be empty.")
    try:
        prior_context = _conversation_context(username,data.conversation_id)
        enriched = message
        if prior_context:
            enriched = "RECENT CONVERSATION CONTEXT (oldest to newest):\n"+prior_context+"\n\nCURRENT USER REQUEST:\n"+message

        response=None; inference_source="vale_core"
        from search_engine.ai_hosting_registry import list_models
        try:
            models=list_models()
        except Exception as registry_error:
            print("AI HOSTING REGISTRY WARNING:", type(registry_error).__name__, flush=True)
            models=[]
        trading_model=next((m for m in models if m["model_key"]=="trading"),None)
        if trading_model and trading_model.get("assigned"):
            # The hosted-model route is a separate inference mode. It receives
            # one research pass here; the normal VALE core owns conditional
            # research through BrainNetwork and must not be searched twice.
            research, research_stats = _research_context(message)
            if research:
                enriched = (enriched+"\n\nCURRENT RESEARCH EVIDENCE (use cautiously; cite source URLs in the answer):\n"+research+
                            "\n\nSeparate verified evidence from uncertainty. Do not invent facts beyond the evidence.")
            from search_engine.ai_hosting_runtime import run_trading
            response=run_trading(enriched,trading_model); inference_source="external_trading_model"
        else:
            # VALECore handles internal questions before external research and
            # asks BrainNetwork for live information only when its task plan requires it.
            research_stats = {"delegated_to_brain_network": True}
            response=vale.process(enriched)
        answer=response if isinstance(response,str) else str(response.get("response") or response.get("answer") or response) if isinstance(response,dict) else str(response)
        import conversation_store
        cid=conversation_store.save_turn(username,data.conversation_id,message,answer,{
            "inference_source":inference_source,"research":research_stats})
        return {"user":message,"vale":response,"inference_source":inference_source,
                "conversation_id":cid,"research":research_stats}
    except HTTPException: raise
    except Exception as exc:
        print(f"VALE CHAT ERROR: {type(exc).__name__}: {exc}",flush=True)
        raise HTTPException(status_code=503,detail=f"VALE chat could not complete: {type(exc).__name__}: {str(exc)[:240]}") from exc


@app.post("/chat-media")
async def chat_media(
    file: UploadFile = File(...),
    message: str = Form(""),
    conversation_id: str = Form(""),
    username: str = Depends(get_current_user),
):
    try:
        raw_data = await file.read()
        media_result = await media_orchestrator.process(
            data=raw_data,
            filename=file.filename,
            content_type=file.content_type,
            user_message=message,
        )
        media_context = media_result.build_brain_context()
        prior_context = _conversation_context(username,conversation_id or None)
        vale_message = (f"USER QUESTION:\n{message.strip()}\n\n{media_context}" if message.strip() else media_context)
        if prior_context:
            vale_message = "RECENT CONVERSATION CONTEXT (oldest to newest):\n"+prior_context+"\n\n"+vale_message

        response = None
        inference_source = "vale_core"
        vision_used = bool((media_result.structured_data or {}).get("vision_model_used"))
        try:
            from search_engine.ai_hosting_registry import list_models
            models = list_models()
        except Exception as registry_error:
            print("AI HOSTING REGISTRY WARNING:", type(registry_error).__name__, flush=True)
            models = []
        trading_model = next((m for m in models if m["model_key"] == "trading"), None)
        if trading_model and trading_model.get("assigned"):
            # Hosted inference mode gets one research pass. The standard VALE
            # core owns its own conditional research when no Trading host is assigned.
            research_context, research_stats = _research_context(message.strip() or media_result.filename)
            if research_context:
                vale_message += "\n\nRELATED RESEARCH EVIDENCE:\n" + research_context + "\nUse it cautiously and distinguish evidence from inference."
            try:
                from search_engine.ai_hosting_runtime import run_trading
                response = run_trading(vale_message, trading_model)
                inference_source = "external_vision_and_trading_models" if vision_used else "external_trading_only_vision_unconfigured"
            except Exception as hosted_error:
                print("HOSTED MODEL PIPELINE ERROR:", type(hosted_error).__name__, flush=True)
                raise HTTPException(status_code=503, detail="A configured hosted model is unavailable. Check AI Model Hosting in Storage Command Center.") from hosted_error
        else:
            research_stats = {"delegated_to_brain_network": True}
            response = vale.process(vale_message)
            if vision_used:
                inference_source = "external_vision_plus_vale_core"
        answer_text=response if isinstance(response,str) else str(response.get("response") or response.get("answer") or response) if isinstance(response,dict) else str(response)
        import conversation_store
        saved_cid=conversation_store.save_turn(username,conversation_id or None,
            "[Media: "+str(file.filename or "upload")+"] "+message,answer_text,
            {"inference_source":inference_source,"media_type":media_result.media_type.value,"research":research_stats})
        return {
            "success": True,
            "conversation_id": saved_cid,
            "inference_source": inference_source,
            "user": message,
            "filename": media_result.filename,
            "media_type": media_result.media_type.value,
            "processing_status": media_result.status.value,
            "vale": response,
            "media": media_result.to_dict(include_full_text=False),
            "research": research_stats,
        }
    except MediaError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"VALE media/model pipeline unavailable: {type(exc).__name__}: {str(exc)[:240]}",
        ) from exc


@app.get("/media/supported")
def supported_media():
    return media_orchestrator.supported_media()


@app.post("/signup")
def signup(data: SignupData):
    try:
        success = create_user(data.username.strip(), data.email.strip(), data.password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        print(f"❌ SIGNUP ERROR | {type(exc).__name__}: {exc}", flush=True)
        raise HTTPException(
            status_code=503,
            detail="Database is unavailable. Check DATABASE_URL and database connectivity.",
        ) from exc

    if not success:
        return {"success": False, "message": "Username or email already exists."}
    return {"success": True, "message": "Account created successfully."}


@app.post("/login")
def login(data: LoginData):
    try:
        success = login_user(data.username.strip(), data.password)
    except Exception as exc:
        print(f"❌ LOGIN ERROR | {type(exc).__name__}: {exc}", flush=True)
        raise HTTPException(
            status_code=503,
            detail="Database is unavailable. Check DATABASE_URL and database connectivity.",
        ) from exc

    if not success:
        return {"success": False, "message": "Invalid username or password."}

    token = create_access_token({"sub": data.username.strip()})
    return {"success": True, "access_token": token, "token_type": "bearer"}


@app.get("/profile")
def profile(username: str = Depends(get_current_user)):
    return {"username": username, "status": "Authenticated", "system": "VALE AI"}


@app.get("/connector/status")
def connector_status(username: str = Depends(get_current_user)):
    return connector.status()


@app.get("/connector/search")
def connector_search(
    q: str,
    num_results: int = 5,
    username: str = Depends(get_current_user),
):
    num_results = max(1, min(int(num_results), 20))
    results = connector.search_web(q, num_results)
    return {
        "query": q,
        "internet_available": connector.internet_available(),
        "result_count": len(results),
        "results": results,
    }


@app.post("/research/save")
def research_save(
    data: ResearchDocument,
    username: str = Depends(get_current_user),
):
    """Save a short research record to VALE's configured storage shelves."""
    if search_storage is None:
        raise HTTPException(
            status_code=503,
            detail="Research storage is not ready.",
        )

    url = (data.url or "").strip()
    if not url.startswith(("https://", "http://")):
        raise HTTPException(
            status_code=400,
            detail="URL must start with http:// or https://.",
        )

    try:
        already_exists = search_storage.exists(url)
        saved = search_storage.save_document(
            url=url,
            title=data.title,
            body=data.body,
            source=data.source,
            market=data.market,
            published_at=data.published_at,
        )

        if not saved and not already_exists:
            raise HTTPException(
                status_code=503,
                detail="No configured storage shelf accepted the research record.",
            )

        return {
            "success": True,
            "status": "saved" if saved else "already_exists",
            "url": url,
            "record_count": search_storage.count(),
        }
    except Exception as error:
        print(
            "RESEARCH SAVE ERROR:",
            type(error).__name__,
            flush=True,
        )
        raise HTTPException(
            status_code=503,
            detail="Research record could not be saved.",
        ) from error


@app.get("/research/search")
def research_search(
    q: str,
    limit: int = 10,
    username: str = Depends(get_current_user),
):
    """Search saved research records."""
    if search_storage is None:
        raise HTTPException(
            status_code=503,
            detail="Research storage is not ready.",
        )

    query = (q or "").strip()
    if not query:
        raise HTTPException(
            status_code=400,
            detail="Write something to search.",
        )

    limit = max(1, min(int(limit), 30))
    try:
        found = search_storage.search(query, limit)
    except Exception as error:
        print(
            "RESEARCH SEARCH ERROR:",
            type(error).__name__,
            flush=True,
        )
        raise HTTPException(
            status_code=503,
            detail="Research search is not available right now.",
        ) from error

    results = [
        {
            "title": item.get("title") or "",
            "summary": item.get("body") or "",
            "url": item.get("url") or "",
            "source": item.get("source") or "",
            "market": item.get("market") or "",
            "published_at": item.get("published_at") or "",
        }
        for item in found
    ]
    return {
        "query": query,
        "result_count": len(results),
        "results": results,
    }


@app.post("/research/jobs")
def research_create_job(
    data: ResearchJobRequest,
    username: str = Depends(get_current_user),
):
    """Queue a web search and save its short metadata into VALE Research storage."""
    if research_queue is None:
        raise HTTPException(status_code=503, detail="Research queue is not available.")
    try:
        job = research_queue.enqueue_job(
            job_type="web_search_save",
            payload={"query": data.query.strip(), "num_results": data.num_results, "market": data.market.strip() or "general"},
            max_attempts=data.max_attempts,
            run_at=data.run_at,
        )
        return {"success": True, "message": "Research job queued.", "job": job}
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except Exception as error:
        print("RESEARCH JOB CREATE ERROR:", type(error).__name__, flush=True)
        raise HTTPException(status_code=503, detail="Could not queue the research job. Check queue database connectivity.") from error


@app.get("/research/jobs")
def research_list_jobs(
    status: str | None = None,
    limit: int = 20,
    username: str = Depends(get_current_user),
):
    """List recent research jobs; optionally filter by status."""
    if research_queue is None:
        raise HTTPException(status_code=503, detail="Research queue is not available.")
    allowed = {"queued", "running", "retry_wait", "completed", "failed"}
    if status and status not in allowed:
        raise HTTPException(status_code=400, detail=f"status must be one of: {', '.join(sorted(allowed))}")
    try:
        jobs = research_queue.list_jobs(status=status, limit=limit)
        return {"count": len(jobs), "jobs": jobs}
    except Exception as error:
        print("RESEARCH JOB LIST ERROR:", type(error).__name__, flush=True)
        raise HTTPException(status_code=503, detail="Could not read research jobs.") from error


@app.get("/research/jobs/{job_id}")
def research_get_job(
    job_id: int,
    username: str = Depends(get_current_user),
):
    if research_queue is None:
        raise HTTPException(status_code=503, detail="Research queue is not available.")
    try:
        job = research_queue.get_job(job_id)
    except Exception as error:
        print("RESEARCH JOB GET ERROR:", type(error).__name__, flush=True)
        raise HTTPException(status_code=503, detail="Could not read research job.") from error
    if job is None:
        raise HTTPException(status_code=404, detail="Research job not found.")
    return {"job": job}


@app.post("/research/jobs/{job_id}/retry")
def research_retry_job(
    job_id: int,
    username: str = Depends(get_current_user),
):
    if research_queue is None:
        raise HTTPException(status_code=503, detail="Research queue is not available.")
    try:
        job = research_queue.retry_job(job_id)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except Exception as error:
        print("RESEARCH JOB RETRY ERROR:", type(error).__name__, flush=True)
        raise HTTPException(status_code=503, detail="Could not retry research job.") from error
    if job is None:
        raise HTTPException(status_code=404, detail="Research job not found.")
    return {"success": True, "message": "Research job queued again.", "job": job}


@app.get("/research/status")
def research_status(
    username: str = Depends(get_current_user),
):
    """Report whether the research storage module is loaded and its record count."""
    if search_storage is None:
        return {
            "available": False,
            "record_count": 0,
        }

    try:
        return {
            "available": True,
            "record_count": search_storage.count(),
        }
    except Exception as error:
        print(
            "RESEARCH STATUS ERROR:",
            type(error).__name__,
            flush=True,
        )
        raise HTTPException(
            status_code=503,
            detail="Research storage status is unavailable.",
        ) from error


@app.get("/news/search")
def news_search(
    q: str,
    limit: int = 10,
    username: str = Depends(get_current_user),
):
    if search_storage is None:
        raise HTTPException(status_code=503, detail="News search is not ready.")

    query = (q or "").strip()
    if not query:
        raise HTTPException(status_code=400, detail="Write something to search.")

    limit = max(1, min(int(limit), 30))

    try:
        found = search_storage.search(query, limit)
    except Exception as error:
        print("NEWS SEARCH ERROR:", type(error).__name__)
        raise HTTPException(status_code=503, detail="News search is not available right now.")

    results = [
        {
            "title": item.get("title") or "",
            "summary": item.get("body") or "",
            "url": item.get("url") or "",
            "source": item.get("source") or "",
            "markets": [x for x in (item.get("market") or "").split(",") if x],
            "published_at": item.get("published_at") or "",
        }
        for item in found
    ]

    return {"query": query, "result_count": len(results), "results": results}
