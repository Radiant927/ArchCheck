"""Runtime configuration for the AgentArts high-code agent.

Importing this module prepares the environment expected by the existing
``llm/client.py`` (OpenAI-compatible MaaS endpoint) *before* any ``core`` or
``agents`` module is imported.
"""
import os
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

# AgentArts/MaaS template names -> existing llm.client names.
os.environ.setdefault("LLM_API_KEY", os.environ.get("MODEL_API_KEY", ""))
os.environ.setdefault(
    "LLM_BASE_URL",
    os.environ.get("MODEL_URL", "https://api.modelarts-maas.com/openai/v1"),
)
os.environ.setdefault("LLM_API_STYLE", "openai")
os.environ.setdefault("LLM_MODEL", os.environ.get("MODEL_NAME", "deepseek-v4.1-flash"))
os.environ.setdefault("LLM_MAX_TOKENS", "1600")


def _int(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _bool(name, default=False):
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


_DEFAULT_SESSION_ROOT = (
    Path("/home/session")
    if Path("/home/session").is_dir()
    else Path(tempfile.gettempdir()) / "archcheck"
)
SESSION_ROOT = Path(os.environ.get("SESSION_ROOT") or _DEFAULT_SESSION_ROOT)
OUTPUT_DIR = Path(os.environ.get("ARCHCHECK_OUTPUT") or (REPO / "output"))

MAX_IFC_MB = _int("MAX_IFC_MB", 200)
MAX_IFC_BYTES = MAX_IFC_MB * 1024 * 1024
WARN_IFC_MB = _int("WARN_IFC_MB", 64)
MAX_ARBITRATIONS = _int("MAX_ARBITRATIONS", 5)
MAX_FINDINGS = _int("MAX_FINDINGS", 200)
MAX_RENDER_FLOORS = _int("MAX_RENDER_FLOORS", 30)
LLM_MAX_CALLS_PER_REVIEW = _int("LLM_MAX_CALLS_PER_REVIEW", 12)
JOB_TIMEOUT_S = _int("JOB_TIMEOUT_S", 1800)
REVIEW_CONCURRENCY = _int("REVIEW_CONCURRENCY", 1)
DOWNLOAD_TIMEOUT_S = _int("DOWNLOAD_TIMEOUT_S", 180)
ALLOW_INSECURE_URL = _bool("ALLOW_INSECURE_URL", False)
ALLOW_LOCAL_PATH = _bool("IFC_LOCAL_PATH", False)
ALLOW_CORS = _bool("ALLOW_CORS", False)
# The runtime image ships only the .txt corpus. Semantic retrieval would try to
# load bge-m3 (large download, slow on 2 vCPU), so it is disabled by default and
# reviewer/arbitrator fall back to deterministic keyword lookup.
DISABLE_SEMANTIC = _bool("DISABLE_SEMANTIC", True)
# Master switch for LLM calls; set 0 for offline runs/tests.
LLM_ENABLED = _bool("LLM_ENABLED", True)
AGENT_RUN_PORT = _int("AGENT_RUN_PORT", 8080)

# Single-runtime multi-agent review: supervisor + domain analysts + reviewer.
# Set MULTI_AGENT_ENABLED=0 to fall back to the original single ReAct agent.
MULTI_AGENT_ENABLED = _bool("MULTI_AGENT_ENABLED", True)
MULTI_AGENT_MAX_LLM_CALLS = _int("MULTI_AGENT_MAX_LLM_CALLS", 10)
MULTI_AGENT_ANALYST_MAX_TOKENS = _int("MULTI_AGENT_ANALYST_MAX_TOKENS", 1200)
MULTI_AGENT_REVIEWER_MAX_TOKENS = _int("MULTI_AGENT_REVIEWER_MAX_TOKENS", 1100)
MULTI_AGENT_MISSION_TIMEOUT_S = _int("MULTI_AGENT_MISSION_TIMEOUT_S", 150)
MULTI_AGENT_WORKERS = _int("MULTI_AGENT_WORKERS", 4)
# Specialist/reviewer LLM calls retry a little harder than the supervisor: a
# transient 429/timeout must not degrade a domain mid-demo.
MULTI_AGENT_LLM_RETRIES = _int("MULTI_AGENT_LLM_RETRIES", 4)

# Parsed-model cache shared across sessions/restarts (IFC parse dominates cold
# load time on 2 vCPU). Keyed by file sha256, gzip JSON, pruned by count.
MODEL_CACHE_MAX = _int("MODEL_CACHE_MAX", 8)
# Session dirs untouched for this many days are pruned at startup.
SESSION_RETENTION_DAYS = _int("SESSION_RETENTION_DAYS", 7)

OBS_ENDPOINT = os.environ.get("OBS_ENDPOINT", "")
OBS_BUCKET = os.environ.get("OBS_BUCKET", "")
OBS_AK = os.environ.get("OBS_AK", "")
OBS_SK = os.environ.get("OBS_SK", "")
OBS_STATIC_BASE = os.environ.get("OBS_STATIC_BASE", "").rstrip("/")
OBS_VIEWER_PREFIX = os.environ.get("OBS_VIEWER_PREFIX", "viewer")
OBS_LINK_EXPIRES = _int("OBS_LINK_EXPIRES", 86400)
OBS_ALLOWED_HOSTS = [
    h.strip()
    for h in os.environ.get(
        "OBS_ALLOWED_HOSTS", "*.myhuaweicloud.com"
    ).split(",")
    if h.strip()
]

DEFAULT_STANDARD = os.environ.get("DEFAULT_STANDARD", "sg")
DEFAULT_LANGUAGE = os.environ.get("DEFAULT_LANGUAGE", "zh")
