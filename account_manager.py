#!/usr/bin/env python3
import http.server
import json
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from typing import Optional

from auth import (
    load_accounts,
    save_accounts,
    import_from_keychain,
    import_from_ide,
    ensure_valid_token,
    parse_jwt_email,
)
from config import (
    HOST,
    PORT,
    UPSTREAM_URL,
    IDE_SETTINGS_FILE,
    OAUTH_CLIENTS,
    OAUTH_TOKEN_URL,
)


def check_for_duplicate(new_email: str, new_refresh_token: str, target_name: str) -> Optional[dict]:
    accounts = load_accounts()
    for acc in accounts:
        if acc.get("name") == target_name:
            continue

        if new_email and acc.get("email") and new_email.lower() == acc.get("email").lower():
            return acc

        if new_refresh_token and acc.get("refresh_token") == new_refresh_token:
            return acc

    return None


def add_or_update_account(account: dict) -> bool:
    name = account["name"]
    email = account.get("email", "")
    rt = account.get("refresh_token", "")

    dup = check_for_duplicate(email, rt, name)
    if dup:
        print(f"[WARN] Duplicate account detected: '{email or rt[:20]}' already saved as '{dup['name']}'.")
        print(f"[ERROR] Registration of '{name}' cancelled.")
        return False

    accounts = load_accounts()
    existing = next((a for a in accounts if a["name"] == name), None)
    if existing:
        accounts.remove(existing)
        print(f"[INFO] Updating existing account '{name}'...")

    accounts.append(account)
    save_accounts(accounts)
    return True


class OAuthCallbackHandler(http.server.BaseHTTPRequestHandler):
    auth_code = None

    def do_GET(self):
        query = urllib.parse.urlparse(self.path).query
        params = urllib.parse.parse_qs(query)

        if "code" in params:
            OAuthCallbackHandler.auth_code = params["code"][0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            html = """<!DOCTYPE html>
<html>
<body style="font-family: system-ui, sans-serif; text-align: center; padding-top: 50px;">
    <h2 style="color: #059669;">Authorization Successful</h2>
    <p>Authentication complete. You may close this window and return to your terminal.</p>
</body>
</html>"""
            self.wfile.write(html.encode("utf-8"))
        else:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b"Error: Missing authorization code.")

    def log_message(self, format, *args):
        pass


def cmd_login_browser(name: str) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("localhost", 0))
        callback_port = s.getsockname()[1]

    client = OAUTH_CLIENTS[0]
    client_id = client["client_id"]
    client_secret = client["client_secret"]
    redirect_uri = f"http://localhost:{callback_port}/oauth-callback"

    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": (
            "https://www.googleapis.com/auth/cloud-platform "
            "https://www.googleapis.com/auth/userinfo.email "
            "https://www.googleapis.com/auth/userinfo.profile "
            "https://www.googleapis.com/auth/cclog "
            "https://www.googleapis.com/auth/experimentsandconfigs"
        ),
        "access_type": "offline",
        "prompt": "select_account consent",
    }

    login_url = f"https://accounts.google.com/o/oauth2/v2/auth?{urllib.parse.urlencode(params)}"

    print(f"[INFO] Initiating browser authentication for '{name}'")
    print(f"[INFO] If browser does not open automatically, visit:\n{login_url}\n")

    server = http.server.HTTPServer(("localhost", callback_port), OAuthCallbackHandler)
    server.timeout = 180

    webbrowser.open(login_url)
    print("[INFO] Awaiting callback on local listener...")

    server.handle_request()

    code = OAuthCallbackHandler.auth_code
    if not code:
        print("[ERROR] Authorization aborted or request timed out.")
        return

    print("[INFO] Exchanging authorization code for OAuth tokens...")
    token_data = urllib.parse.urlencode({
        "client_id": client_id,
        "client_secret": client_secret,
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
    }).encode("utf-8")

    req = urllib.request.Request(OAUTH_TOKEN_URL, data=token_data)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            access_token = data.get("access_token", "")
            refresh_token = data.get("refresh_token", "")
            expires_in = data.get("expires_in", 3600)
            email = parse_jwt_email(data.get("id_token", ""))

            if not refresh_token:
                print("[ERROR] Upstream OAuth did not return a refresh_token.")
                return

            account = {
                "name": name,
                "email": email,
                "access_token": access_token,
                "refresh_token": refresh_token,
                "expires_at": time.time() + expires_in,
                "status": "active",
                "cooldown_until": 0,
                "source": "browser",
            }

            if add_or_update_account(account):
                print(f"[OK] Account '{name}' registered successfully.")
                print(f"     Email: {email}")

    except urllib.error.HTTPError as e:
        print(f"[ERROR] Token exchange failed: HTTP {e.code} - {e.read().decode('utf-8')}")
    except Exception as e:
        print(f"[ERROR] Connection failure during token exchange: {e}")


def cmd_import(name: str, source: str = "auto") -> None:
    imported = None
    source_name = ""

    if source == "ide":
        imported = import_from_ide(name)
        source_name = "Antigravity IDE"
    elif source == "cli":
        imported = import_from_keychain(name)
        source_name = "Antigravity CLI (Keychain)"
    else:
        ide_acc = import_from_ide(name)
        cli_acc = import_from_keychain(name)
        existing_emails = {a.get("email") for a in load_accounts() if a.get("email")}

        if ide_acc and ide_acc.get("email") not in existing_emails:
            imported = ide_acc
            source_name = "Antigravity IDE"
        elif ide_acc:
            imported = ide_acc
            source_name = "Antigravity IDE"
        elif cli_acc:
            imported = cli_acc
            source_name = "Antigravity CLI"

    if not imported:
        print(f"[ERROR] Could not extract active session from {source_name or 'any detected source'}.")
        return

    if add_or_update_account(imported):
        print(f"[OK] Account '{name}' imported from [{source_name}].")
        print(f"     Email: {imported.get('email', 'unknown')}")


def cmd_list() -> None:
    accounts = load_accounts()
    if not accounts:
        print("[INFO] Account pool is empty.")
        print("       Use 'python3 account_manager.py login <name>' to register an account.")
        return

    now = time.time()
    header_fmt = "{:<12} {:<32} {:<12} {:<10} {:<12}"
    print("-" * 80)
    print(header_fmt.format("NAME", "EMAIL", "SOURCE", "STATUS", "COOLDOWN"))
    print("-" * 80)
    for a in accounts:
        name = a.get("name", "-")
        email = a.get("email", "-") or "-"
        src = a.get("source", "-")
        cooldown_until = a.get("cooldown_until", 0)

        if cooldown_until > now:
            rem = int(cooldown_until - now)
            status = "COOLDOWN"
            cooldown_str = f"{rem // 60}m {rem % 60}s"
        else:
            status = "ACTIVE"
            cooldown_str = "ready"

        print(header_fmt.format(name, email, src, status, cooldown_str))
    print("-" * 80)


def cmd_remove(name: str) -> None:
    accounts = load_accounts()
    filtered = [a for a in accounts if a.get("name") != name]
    if len(filtered) == len(accounts):
        print(f"[WARN] Account '{name}' not found.")
        return
    save_accounts(filtered)
    print(f"[OK] Account '{name}' removed.")


def parse_available_models(payload: dict) -> dict:
    """
    Extract normalized model entries and selector IDs from Cloud Code
    /v1internal:fetchAvailableModels JSON payload.
    """
    if not isinstance(payload, dict):
        return {"models": [], "selector_ids": [], "top_keys": []}

    selector_ids = []
    for sort_block in payload.get("agentModelSorts") or []:
        if not isinstance(sort_block, dict):
            continue
        for group in sort_block.get("groups") or []:
            if not isinstance(group, dict):
                continue
            for mid in group.get("modelIds") or []:
                if isinstance(mid, str) and mid not in selector_ids:
                    selector_ids.append(mid)

    selector_set = set(selector_ids)
    parsed = []
    seen_ids = set()

    raw_models = payload.get("models")
    if not raw_models:
        raw_models = payload.get("availableModels")

    if isinstance(raw_models, dict):
        for model_id, meta in raw_models.items():
            if not isinstance(meta, dict):
                meta = {}
            quota = meta.get("quotaInfo") if isinstance(meta.get("quotaInfo"), dict) else {}
            display_name = meta.get("displayName") or meta.get("name") or meta.get("model") or model_id
            parsed.append({
                "id": str(model_id),
                "display_name": str(display_name),
                "remaining_fraction": quota.get("remainingFraction"),
                "reset_time": quota.get("resetTime"),
                "in_selector": (model_id in selector_set) if selector_set else True,
            })
            seen_ids.add(str(model_id))
    elif isinstance(raw_models, list):
        for item in raw_models:
            if isinstance(item, str):
                model_id = item
                meta = {}
            elif isinstance(item, dict):
                model_id = (
                    item.get("id")
                    or item.get("modelId")
                    or item.get("model")
                    or item.get("name")
                    or ""
                )
                meta = item
            else:
                continue
            if not model_id:
                continue
            quota = meta.get("quotaInfo") if isinstance(meta.get("quotaInfo"), dict) else {}
            display_name = meta.get("displayName") or meta.get("model") or model_id
            parsed.append({
                "id": str(model_id),
                "display_name": str(display_name),
                "remaining_fraction": quota.get("remainingFraction"),
                "reset_time": quota.get("resetTime"),
                "in_selector": (model_id in selector_set) if selector_set else True,
            })
            seen_ids.add(str(model_id))

    for mid in selector_ids:
        if mid not in seen_ids:
            parsed.append({
                "id": mid,
                "display_name": mid,
                "remaining_fraction": None,
                "reset_time": None,
                "in_selector": True,
            })

    return {
        "models": parsed,
        "selector_ids": selector_ids,
        "top_keys": list(payload.keys()),
    }


def summarize_model_families(models: list[dict]) -> str:
    """Build a concise summary of Gemini 4 / Orchestrator / Claude 5.5 availability."""
    if not models:
        return "no models parsed"

    visible = [m for m in models if m.get("in_selector", True)]
    haystacks = [
        f"{m.get('id', '')} {m.get('display_name', '')}".lower()
        for m in models
    ]

    def _has(*needles: str) -> bool:
        return any(all(n in h for n in needles) for h in haystacks)

    g4_parts = []
    if _has("neon") and not all("orchestrator" in h for h in haystacks if "neon" in h):
        g4_parts.append("Neon")
    if _has("hydrogen"):
        g4_parts.append("Hydrogen")
    if _has("argon") and not all("orchestrator" in h for h in haystacks if "argon" in h):
        g4_parts.append("Argon")
    if _has("carbon"):
        g4_parts.append("Carbon")

    orch = _has("orchestrator")
    claude55 = _has("opus", "5.5") or _has("opus-5-5") or _has("sonnet", "5.5") or _has("sonnet-5-5")
    g38 = _has("3.8") or _has("3-8")

    tags = []
    if g4_parts:
        tags.append("Gemini 4 [" + ", ".join(g4_parts) + "]")
    else:
        tags.append("NO Gemini 4")
    if orch:
        tags.append("Orchestrator")
    if claude55:
        tags.append("Claude 5.5")
    if g38:
        tags.append("Gemini 3.8")

    selector_count = len(visible) if visible else len(models)
    return f"{selector_count} selector/{len(models)} total: " + " | ".join(tags)


def fetch_account_tier_and_project(token: str) -> tuple[Optional[str], Optional[str]]:
    """
    Query /v1internal:loadCodeAssist to resolve the account's Cloud Code
    project ID and subscription tier name/id without mutating account state.
    """
    url = f"{UPSTREAM_URL}/v1internal:loadCodeAssist"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "User-Agent": "AntigravityRotator/1.0",
            "Content-Type": "application/json",
        },
        data=json.dumps({"metadata": {"ideType": "ANTIGRAVITY"}}).encode("utf-8"),
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status != 200:
                return None, None
            data = json.loads(resp.read().decode("utf-8", errors="replace") or "{}")
    except Exception:
        return None, None

    if not isinstance(data, dict):
        return None, None

    project = data.get("cloudaicompanionProject")
    if isinstance(project, dict):
        project = project.get("id") or project.get("projectId")
    if not isinstance(project, str) or not project:
        project = None

    tier_obj = data.get("paidTier") or data.get("currentTier")
    tier_label = None
    if isinstance(tier_obj, dict):
        tier_label = tier_obj.get("name") or tier_obj.get("id")
    elif isinstance(tier_obj, str):
        tier_label = tier_obj

    return project, tier_label


def cmd_test(show_models: bool = False, show_all: bool = False, target_name: Optional[str] = None) -> None:
    accounts = load_accounts()
    if target_name:
        accounts = [a for a in accounts if a.get("name") == target_name]
        if not accounts:
            print(f"[WARN] Account '{target_name}' not found.")
            return

    if not accounts:
        print("[WARN] No accounts available to test.")
        return

    print("[INFO] Validating accounts via Google Cloud Code API...\n")
    for a in accounts:
        name = a.get("name")
        email = a.get("email", "no-email")
        print(f"Testing [{name}] ({email})... ", end="", flush=True)

        token = ensure_valid_token(a, persist=True)
        if not token:
            print("FAILED (Token refresh failed)")
            continue

        project_id, tier_label = fetch_account_tier_and_project(token)
        req_body = json.dumps({"project": project_id}).encode("utf-8") if project_id else b"{}"

        test_url = f"{UPSTREAM_URL}/v1internal:fetchAvailableModels"
        req = urllib.request.Request(
            test_url,
            headers={
                "Authorization": f"Bearer {token}",
                "User-Agent": "AntigravityRotator/1.0",
                "Content-Type": "application/json",
            },
            data=req_body,
        )

        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw_body = resp.read().decode("utf-8", errors="replace")
                if resp.status == 200:
                    try:
                        payload = json.loads(raw_body) if raw_body else {}
                    except json.JSONDecodeError:
                        payload = {}
                    parsed_info = parse_available_models(payload)
                    models = parsed_info["models"]
                    summary = summarize_model_families(models)
                    tier_tag = f"[{tier_label}] " if tier_label else ""
                    print(f"OK (HTTP 200) {tier_tag}-> {summary}")
                    if not models and parsed_info["top_keys"]:
                        print(f"     [DEBUG] Empty model parse; payload keys: {parsed_info['top_keys']}")
                    if (show_models or show_all) and models:
                        display_list = models if show_all else ([m for m in models if m.get("in_selector", True)] or models)
                        for m in display_list:
                            rem = m.get("remaining_fraction")
                            quota_str = f" [quota: {rem * 100:.0f}%]" if isinstance(rem, (int, float)) else ""
                            hidden_str = " [non-selector]" if show_all and not m.get("in_selector", True) else ""
                            disp = m.get("display_name")
                            mid = m.get("id")
                            label = f"{disp} ({mid})" if disp and disp != mid else mid
                            print(f"     - {label}{quota_str}{hidden_str}")
                else:
                    print(f"WARN (HTTP {resp.status})")
        except urllib.error.HTTPError as e:
            if e.code == 429:
                print("FAILED (HTTP 429 Quota Exceeded)")
            else:
                print(f"FAILED (HTTP {e.code})")
        except Exception as e:
            print(f"FAILED ({e})")

    if target_name:
        # Preserve full account list on disk when testing a subset
        all_accounts = load_accounts()
        updated_map = {a.get("name"): a for a in accounts}
        merged = [updated_map.get(a.get("name"), a) for a in all_accounts]
        save_accounts(merged)
    else:
        save_accounts(accounts)


def configure_ide(silent: bool = False) -> None:
    if not IDE_SETTINGS_FILE.exists():
        settings = {}
    else:
        try:
            settings = json.loads(IDE_SETTINGS_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            settings = {}

    target_url = f"http://{HOST}:{PORT}"
    if settings.get("jetski.cloudCodeUrl") == target_url:
        return

    settings["jetski.cloudCodeUrl"] = target_url
    IDE_SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    IDE_SETTINGS_FILE.write_text(json.dumps(settings, indent=4, ensure_ascii=False), encoding="utf-8")
    if not silent:
        print(f"[OK] Antigravity IDE configuration updated:")
        print(f"     'jetski.cloudCodeUrl': '{target_url}'")
        print(f"     Settings file: {IDE_SETTINGS_FILE}")


def unconfigure_ide(silent: bool = False) -> None:
    if not IDE_SETTINGS_FILE.exists():
        if not silent:
            print("[INFO] IDE settings.json not found.")
        return

    try:
        settings = json.loads(IDE_SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return

    if "jetski.cloudCodeUrl" in settings:
        del settings["jetski.cloudCodeUrl"]
        IDE_SETTINGS_FILE.write_text(json.dumps(settings, indent=4, ensure_ascii=False), encoding="utf-8")
        if not silent:
            print("[OK] Parameter 'jetski.cloudCodeUrl' removed from IDE settings. Default restored.")
    else:
        if not silent:
            print("[INFO] 'jetski.cloudCodeUrl' is not present in settings.")


def cmd_configure_ide() -> None:
    configure_ide(silent=False)


def cmd_unconfigure_ide() -> None:
    unconfigure_ide(silent=False)


def cmd_reset_cooldown(name: Optional[str] = None) -> None:
    accounts = load_accounts()
    updated = False
    for acc in accounts:
        if name is None or acc.get("name") == name:
            acc["cooldown_until"] = 0
            updated = True

    if updated:
        save_accounts(accounts)
        if name:
            print(f"[OK] Cooldown reset for account '{name}'.")
        else:
            print("[OK] Cooldown reset for all accounts.")
    else:
        if name:
            print(f"[WARN] Account '{name}' not found.")
        else:
            print("[INFO] No accounts configured.")


def print_help() -> None:
    print("""Antigravity Account Manager CLI:
----------------------------------------
  python3 account_manager.py login <name>       - Authenticate new account via browser
  python3 account_manager.py import-ide <name>   - Import current account from Antigravity IDE
  python3 account_manager.py import-cli <name>   - Import current account from Antigravity CLI
  python3 account_manager.py list                       - List all registered accounts and status
  python3 account_manager.py test [--models] [--all] [name] - Validate tokens, tier, and available models
  python3 account_manager.py reset [name]               - Reset cooldown for one or all accounts
  python3 account_manager.py remove <name>      - Remove account from pool
  python3 account_manager.py configure-ide      - Configure Antigravity IDE to route via proxy
  python3 account_manager.py unconfigure-ide    - Revert Antigravity IDE settings to default
""")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print_help()
        sys.exit(0)

    cmd = sys.argv[1].lower()

    if cmd == "login" and len(sys.argv) > 2:
        cmd_login_browser(sys.argv[2])
    elif cmd == "import" and len(sys.argv) > 2:
        cmd_import(sys.argv[2], source="auto")
    elif cmd in ("import-ide", "ide") and len(sys.argv) > 2:
        cmd_import(sys.argv[2], source="ide")
    elif cmd in ("import-cli", "cli") and len(sys.argv) > 2:
        cmd_import(sys.argv[2], source="cli")
    elif cmd == "list":
        cmd_list()
    elif cmd in ("reset", "reset-cooldown"):
        target_acc = sys.argv[2] if len(sys.argv) > 2 else None
        cmd_reset_cooldown(target_acc)
    elif cmd == "remove" and len(sys.argv) > 2:
        cmd_remove(sys.argv[2])
    elif cmd == "test":
        args = sys.argv[2:]
        show_models = any(arg in ("--models", "-m", "--verbose", "-v") for arg in args)
        show_all = any(arg in ("--all", "-a") for arg in args)
        target_acc = next((arg for arg in args if not arg.startswith("-")), None)
        cmd_test(show_models=show_models, show_all=show_all, target_name=target_acc)
    elif cmd == "configure-ide":
        cmd_configure_ide()
    elif cmd == "unconfigure-ide":
        cmd_unconfigure_ide()
    else:
        print_help()
