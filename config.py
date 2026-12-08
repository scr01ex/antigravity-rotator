import codecs
import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _load_env_file(filepath: Path) -> None:
    if not filepath.is_file():
        return
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                key = key.strip()
                val = val.strip().strip("'\"")
                if key and key not in os.environ:
                    os.environ[key] = val
    except OSError:
        pass


_load_env_file(BASE_DIR / ".env")

HOST = os.getenv("ROTATOR_HOST", "127.0.0.1")
PORT = int(os.getenv("ROTATOR_PORT", "8888"))
UPSTREAM_URL = os.getenv("UPSTREAM_URL", "https://daily-cloudcode-pa.googleapis.com")
COOLDOWN_SECONDS = int(os.getenv("COOLDOWN_SECONDS", "1800"))
COOLDOWN_BUFFER_SECONDS = int(os.getenv("COOLDOWN_BUFFER_SECONDS", "20"))
UPSTREAM_TIMEOUT = int(os.getenv("UPSTREAM_TIMEOUT", "120"))

def parse_account_list(raw_value: str) -> frozenset[str]:
    return frozenset(item.strip() for item in raw_value.split(",") if item.strip())


def parse_ordered_account_list(raw_value: str) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for item in raw_value.split(","):
        clean = item.strip()
        if clean and clean not in seen:
            seen.add(clean)
            ordered.append(clean)
    return ordered


ACCOUNTS_FILE = Path(os.getenv("ACCOUNTS_FILE", str(BASE_DIR / "accounts.json"))).resolve()
ROUTING_FILE = Path(os.getenv("ROUTING_FILE", str(BASE_DIR / "routing.json"))).resolve()
LOG_FILE = Path(os.getenv("ROTATOR_LOG_FILE", str(BASE_DIR / "rotator.log"))).resolve()
LOG_MAX_BYTES = int(os.getenv("ROTATOR_LOG_MAX_BYTES", str(5 * 1024 * 1024)))
LOG_BACKUP_COUNT = int(os.getenv("ROTATOR_LOG_BACKUP_COUNT", "2"))

IDE_INCLUDE_ACCOUNTS = parse_account_list(os.getenv("IDE_INCLUDE_ACCOUNTS", ""))
IDE_EXCLUDE_ACCOUNTS = parse_account_list(os.getenv("IDE_EXCLUDE_ACCOUNTS", ""))
GENERATE_CONTENT_INCLUDE_ACCOUNTS = parse_account_list(
    os.getenv("GENERATE_CONTENT_INCLUDE_ACCOUNTS", "")
)
GENERATE_CONTENT_EXCLUDE_ACCOUNTS = parse_account_list(
    os.getenv("GENERATE_CONTENT_EXCLUDE_ACCOUNTS", "")
)


def _normalize_routing_list(val) -> list[str]:
    if val is None:
        return []
    if isinstance(val, str):
        return parse_ordered_account_list(val)
    if isinstance(val, (list, tuple, set, frozenset)):
        return parse_ordered_account_list(",".join(str(x) for x in val))
    return []


def load_routing_overrides(routing_path: Path = ROUTING_FILE) -> dict:
    if not routing_path.is_file():
        return {}
    try:
        import json

        data = json.loads(routing_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_routing_overrides(data: dict, routing_path: Path = ROUTING_FILE) -> None:
    import json

    cleaned = {
        k: _normalize_routing_list(v)
        for k, v in data.items()
        if k in ("ide_include", "ide_exclude", "api_include", "api_exclude") and v is not None
    }
    if not cleaned:
        if routing_path.exists():
            routing_path.unlink()
        return
    routing_path.parent.mkdir(parents=True, exist_ok=True)
    routing_path.write_text(json.dumps(cleaned, indent=2) + "\n", encoding="utf-8")


def get_effective_routing(routing_path: Path = ROUTING_FILE) -> dict[str, frozenset[str]]:
    """Return effective include/exclude sets combining `.env` defaults with `routing.json` overrides."""
    overrides = load_routing_overrides(routing_path)

    def _pick(override_key: str, env_default: frozenset[str]) -> frozenset[str]:
        if override_key in overrides and overrides[override_key] is not None:
            return frozenset(_normalize_routing_list(overrides[override_key]))
        return env_default

    return {
        "ide_include": _pick("ide_include", IDE_INCLUDE_ACCOUNTS),
        "ide_exclude": _pick("ide_exclude", IDE_EXCLUDE_ACCOUNTS),
        "api_include": _pick("api_include", GENERATE_CONTENT_INCLUDE_ACCOUNTS),
        "api_exclude": _pick("api_exclude", GENERATE_CONTENT_EXCLUDE_ACCOUNTS),
    }

def get_ide_user_dir() -> Path:
    if sys.platform == "win32":
        appdata = os.getenv("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData/Roaming"
        return base / "Antigravity IDE/User"
    elif sys.platform == "darwin":
        return Path.home() / "Library/Application Support/Antigravity IDE/User"
    else:
        xdg_config = os.getenv("XDG_CONFIG_HOME")
        base = Path(xdg_config) if xdg_config else Path.home() / ".config"
        return base / "Antigravity IDE/User"


IDE_USER_DIR = get_ide_user_dir()
_custom_ide_settings = os.getenv("IDE_SETTINGS_FILE")
IDE_SETTINGS_FILE = (
    Path(_custom_ide_settings).resolve()
    if _custom_ide_settings
    else IDE_USER_DIR / "settings.json"
)

OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"

_DEFAULT_OAUTH_CLIENTS = [
    {
        "client_id": codecs.decode("1071006060591-gzuffva2u21yper235igbybwu4t403rc.nccf.tbbtyrhfrepbagrag.pbz", "rot_13"),
        "client_secret": codecs.decode("TBPFCK-X58SJE486YqYW1zYO8fKP4m6dQNs", "rot_13"),
    },
    {
        "client_id": codecs.decode("884354919052-36gep1wwo3gthvnp32bi6pbq268p5oyu.nccf.tbbtyrhfrepbagrag.pbz", "rot_13"),
        "client_secret": codecs.decode("TBPFCK-9LDJcS7EJQP0DGqw-LkXZjE0MgfK", "rot_13"),
    },
]

_custom_c1_id = os.getenv("OAUTH_CLIENT_ID_1")
_custom_c1_secret = os.getenv("OAUTH_CLIENT_SECRET_1")
_custom_c2_id = os.getenv("OAUTH_CLIENT_ID_2")
_custom_c2_secret = os.getenv("OAUTH_CLIENT_SECRET_2")

OAUTH_CLIENTS = []
if _custom_c1_id and _custom_c1_secret:
    OAUTH_CLIENTS.append({"client_id": _custom_c1_id, "client_secret": _custom_c1_secret})
if _custom_c2_id and _custom_c2_secret:
    OAUTH_CLIENTS.append({"client_id": _custom_c2_id, "client_secret": _custom_c2_secret})

if not OAUTH_CLIENTS:
    OAUTH_CLIENTS = _DEFAULT_OAUTH_CLIENTS

