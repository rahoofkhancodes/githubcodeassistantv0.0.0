"""GitHub Code Assistant — Streamlit chat UI.

Talks to the FastAPI backend at API_BASE (default http://localhost:8000).
Run with:
    streamlit run ui/app.py

Override the backend URL:
    API_BASE=http://your-server:8000 streamlit run ui/app.py
"""
import os
import uuid

import requests
import streamlit as st

# ── Config ────────────────────────────────────────────────────────
API_BASE = os.getenv("API_BASE", "http://localhost:8000").rstrip("/")

st.set_page_config(
    page_title="Code Assistant",
    page_icon="⚡",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── Session state defaults ─────────────────────────────────────────
if "user_id"  not in st.session_state:
    st.session_state.user_id = f"user_{uuid.uuid4().hex[:8]}"
if "messages" not in st.session_state:
    st.session_state.messages = []   # [{role, content, sources}]
if "active_repo" not in st.session_state:
    st.session_state.active_repo = ""  # "" = all repos


# ── Helpers ───────────────────────────────────────────────────────
@st.cache_data(ttl=15)
def fetch_repos() -> list[dict]:
    """Fetch indexed repos from GET /repos. Cached for 15 s."""
    try:
        r = requests.get(f"{API_BASE}/repos", timeout=5)
        r.raise_for_status()
        data = r.json()
        # endpoint returns {"repos": [...]} — extract the list
        return data["repos"] if isinstance(data, dict) else data
    except Exception:
        return []


def check_health() -> bool:
    try:
        r = requests.get(f"{API_BASE}/health/live", timeout=3)
        return r.ok
    except Exception:
        return False


def ask_question(question: str, repo: str | None) -> dict:
    """POST /ask and return {answer, sources}."""
    payload: dict = {"user_id": st.session_state.user_id, "question": question}
    if repo:
        payload["repo"] = repo
    r = requests.post(f"{API_BASE}/ask", json=payload, timeout=60)
    r.raise_for_status()
    return r.json()


def index_repo(repo_url: str, admin_token: str) -> dict:
    """POST /repos to index a new repo."""
    r = requests.post(
        f"{API_BASE}/repos",
        json={"repo_url": repo_url},
        headers={"Authorization": f"Bearer {admin_token}"},
        timeout=300,   # indexing can take a few minutes
    )
    r.raise_for_status()
    return r.json()


# ── Sidebar ───────────────────────────────────────────────────────
with st.sidebar:
    st.markdown("## ⚡ Code Assistant")
    st.caption(f"Backend: `{API_BASE}`")

    # Health status
    online = check_health()
    if online:
        st.success("Server online", icon="🟢")
    else:
        st.error("Server offline — start uvicorn first", icon="🔴")

    st.divider()

    # Repo selector
    st.markdown("### Repositories")
    repos = fetch_repos()

    repo_options = ["All repos"] + [r["repo"] for r in repos]
    repo_labels  = {
        "All repos": "All repos",
        **{r["repo"]: f"{r['repo']}  ({r['chunks']:,} chunks)" for r in repos},
    }

    selected_label = st.radio(
        label="Select repo",
        options=repo_options,
        format_func=lambda x: repo_labels.get(x, x),
        label_visibility="collapsed",
    )
    st.session_state.active_repo = "" if selected_label == "All repos" else selected_label

    if not repos:
        st.info("No repos indexed yet. Use the panel below to add one.", icon="ℹ️")

    st.divider()

    # Admin: index a repo
    with st.expander("Index a repo  🔑", expanded=False):
        repo_url    = st.text_input("Repo URL", placeholder="https://github.com/org/repo")
        admin_token = st.text_input("Admin token", type="password")
        if st.button("Index", use_container_width=True, type="primary"):
            if not repo_url:
                st.warning("Enter a repo URL")
            elif not admin_token:
                st.warning("Enter the admin token")
            else:
                with st.spinner("Indexing… this can take 30–60 seconds"):
                    try:
                        result = index_repo(repo_url, admin_token)
                        st.success(
                            f"Indexed **{result['repo']}** — "
                            f"{result['chunks_indexed']:,} chunks",
                            icon="✅",
                        )
                        # Bust the repo list cache so new repo appears immediately
                        fetch_repos.clear()
                        st.rerun()
                    except requests.HTTPError as e:
                        try:
                            detail = e.response.json().get("detail", str(e))
                        except Exception:
                            detail = str(e)
                        st.error(f"Failed: {detail}", icon="❌")
                    except Exception as e:
                        st.error(f"Error: {e}", icon="❌")

    st.divider()

    # Clear chat
    if st.button("Clear chat", use_container_width=True):
        st.session_state.messages = []
        st.rerun()

    st.caption(f"Session ID: `{st.session_state.user_id}`")


# ── Main chat area ─────────────────────────────────────────────────
active_repo = st.session_state.active_repo
header_repo = f"**{active_repo}**" if active_repo else "**all repos**"
st.markdown(f"### Ask about {header_repo}")

# Render conversation history
for msg in st.session_state.messages:
    with st.chat_message(msg["role"], avatar="👤" if msg["role"] == "user" else "⚡"):
        st.markdown(msg["content"])

        # Show retrieved sources for assistant messages
        if msg["role"] == "assistant" and msg.get("sources"):
            sources = msg["sources"]
            with st.expander(f"Sources ({len(sources)})", expanded=False):
                for i, src in enumerate(sources):
                    meta        = src.get("meta") or {}
                    file_path   = meta.get("file") or src.get("file", "")
                    symbol      = meta.get("symbol", "")
                    start_line  = meta.get("start_line", "")
                    end_line    = meta.get("end_line", "")
                    repo_name   = src.get("repo", "")
                    score       = src.get("score")
                    text        = src.get("text") or meta.get("text", "")

                    # Header line
                    parts = []
                    if repo_name:  parts.append(f"`{repo_name}`")
                    if file_path:  parts.append(f"`{file_path}`")
                    if symbol:     parts.append(f"· `{symbol}`")
                    if start_line: parts.append(f"L{start_line}–{end_line}")
                    if score is not None: parts.append(f"· {score*100:.0f}% match")

                    st.markdown(" ".join(parts) if parts else f"Source {i+1}")
                    if text:
                        st.code(text, language="python")

# Empty state hint
if not st.session_state.messages:
    st.markdown("")
    cols = st.columns(2)
    suggestions = [
        "How does the RAG search work?",
        "What chunking strategy is used for Python files?",
        "How is chat history stored in Redis?",
        "Explain the FastAPI startup sequence",
    ]
    for col, suggestion in zip(cols * 2, suggestions):
        with col:
            if st.button(suggestion, use_container_width=True):
                st.session_state._pending_question = suggestion
                st.rerun()

# Handle suggestion button clicks
if hasattr(st.session_state, "_pending_question"):
    question = st.session_state._pending_question
    del st.session_state._pending_question

    st.session_state.messages.append({"role": "user", "content": question, "sources": []})

    with st.chat_message("assistant", avatar="⚡"):
        with st.spinner("Thinking…"):
            try:
                data = ask_question(question, active_repo or None)
                answer  = data.get("answer", "No answer returned.")
                sources = data.get("sources", [])
            except requests.HTTPError as e:
                try:
                    answer = f"Error {e.response.status_code}: {e.response.json().get('detail', str(e))}"
                except Exception:
                    answer = str(e)
                sources = []
            except Exception as e:
                answer  = f"Could not reach the server: {e}"
                sources = []

        st.markdown(answer)
        if sources:
            with st.expander(f"Sources ({len(sources)})", expanded=False):
                for i, src in enumerate(sources):
                    meta       = src.get("meta") or {}
                    file_path  = meta.get("file") or src.get("file", "")
                    symbol     = meta.get("symbol", "")
                    start_line = meta.get("start_line", "")
                    end_line   = meta.get("end_line", "")
                    repo_name  = src.get("repo", "")
                    score      = src.get("score")
                    text       = src.get("text") or meta.get("text", "")

                    parts = []
                    if repo_name:  parts.append(f"`{repo_name}`")
                    if file_path:  parts.append(f"`{file_path}`")
                    if symbol:     parts.append(f"· `{symbol}`")
                    if start_line: parts.append(f"L{start_line}–{end_line}")
                    if score is not None: parts.append(f"· {score*100:.0f}% match")

                    st.markdown(" ".join(parts) if parts else f"Source {i+1}")
                    if text:
                        st.code(text, language="python")

    st.session_state.messages.append({"role": "assistant", "content": answer, "sources": sources})
    st.rerun()


# ── Chat input (always at the bottom) ─────────────────────────────
if prompt := st.chat_input("Ask a question about your code…", disabled=not online):

    st.session_state.messages.append({"role": "user", "content": prompt, "sources": []})

    with st.chat_message("user", avatar="👤"):
        st.markdown(prompt)

    with st.chat_message("assistant", avatar="⚡"):
        with st.spinner("Thinking…"):
            try:
                data    = ask_question(prompt, active_repo or None)
                answer  = data.get("answer", "No answer returned.")
                sources = data.get("sources", [])
            except requests.HTTPError as e:
                try:
                    answer = f"Error {e.response.status_code}: {e.response.json().get('detail', str(e))}"
                except Exception:
                    answer = str(e)
                sources = []
            except Exception as e:
                answer  = f"Could not reach the server: {e}"
                sources = []

        st.markdown(answer)
        if sources:
            with st.expander(f"Sources ({len(sources)})", expanded=False):
                for i, src in enumerate(sources):
                    meta       = src.get("meta") or {}
                    file_path  = meta.get("file") or src.get("file", "")
                    symbol     = meta.get("symbol", "")
                    start_line = meta.get("start_line", "")
                    end_line   = meta.get("end_line", "")
                    repo_name  = src.get("repo", "")
                    score      = src.get("score")
                    text       = src.get("text") or meta.get("text", "")

                    parts = []
                    if repo_name:  parts.append(f"`{repo_name}`")
                    if file_path:  parts.append(f"`{file_path}`")
                    if symbol:     parts.append(f"· `{symbol}`")
                    if start_line: parts.append(f"L{start_line}–{end_line}")
                    if score is not None: parts.append(f"· {score*100:.0f}% match")

                    st.markdown(" ".join(parts) if parts else f"Source {i+1}")
                    if text:
                        st.code(text, language="python")

    st.session_state.messages.append({"role": "assistant", "content": answer, "sources": sources})
    st.rerun()
