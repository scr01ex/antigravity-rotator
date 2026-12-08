#!/usr/bin/env python3
import argparse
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
    extract_validation_url,
)
from config import (
    HOST,
    PORT,
    UPSTREAM_URL,
    IDE_SETTINGS_FILE,
    OAUTH_CLIENTS,
    OAUTH_TOKEN_URL,
    ROUTING_FILE,
    get_effective_routing,
    load_routing_overrides,
    parse_ordered_account_list,
    save_routing_overrides,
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
    needs_verify = []
    for a in accounts:
        name = a.get("name", "-")
        email = a.get("email", "-") or "-"
        src = a.get("source", "-")
        cooldown_until = a.get("cooldown_until", 0)
        is_verify = a.get("cooldown_reason") == "verification" or bool(a.get("validation_url"))

        if cooldown_until > now:
            rem = int(cooldown_until - now)
            status = "VERIFY" if is_verify else "COOLDOWN"
            cooldown_str = f"{rem // 60}m {rem % 60}s"
            if is_verify:
                needs_verify.append(name)
        elif is_verify:
            status = "VERIFY"
            cooldown_str = "pending"
            needs_verify.append(name)
        else:
            status = "ACTIVE"
            cooldown_str = "ready"

        print(header_fmt.format(name, email, src, status, cooldown_str))
    print("-" * 80)
    print_routing_summary()
    if needs_verify:
        print(f"[TIP] Verification required for: {', '.join(needs_verify)}")
        print("      Run: python3 account_manager.py verify <name>")


def _resolve_pool_names(
    accounts: list[dict],
    include_set: frozenset[str],
    exclude_set: frozenset[str],
) -> list[str]:
    resolved: list[str] = []
    for a in accounts:
        name = a.get("name")
        if not name:
            continue
        if include_set and name not in include_set:
            continue
        if name in exclude_set:
            continue
        resolved.append(name)
    return resolved


def print_routing_summary() -> None:
    accounts = load_accounts()
    routing = get_effective_routing()
    ide_names = _resolve_pool_names(accounts, routing["ide_include"], routing["ide_exclude"])
    api_names = _resolve_pool_names(accounts, routing["api_include"], routing["api_exclude"])
    ide_str = ", ".join(ide_names) if ide_names else "none"
    api_str = ", ".join(api_names) if api_names else "none"
    print(f"[ROUTING] IDE -> [{ide_str}] | API (generateContent) -> [{api_str}]")


def cmd_route(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(
        prog="account_manager.py route",
        description="View or update live per-endpoint account routing pools (stored in routing.json).",
    )
    parser.add_argument("--ide", default=None, help="Accounts allowed for IDE (e.g. acc3,acc4 or 'all').")
    parser.add_argument("--ide-exclude", default=None, help="Accounts excluded from IDE (or 'none').")
    parser.add_argument("--api", default=None, help="Accounts allowed for /v1internal:generateContent (or 'all').")
    parser.add_argument("--api-exclude", default=None, help="Accounts excluded from /v1internal:generateContent (or 'none').")
    parser.add_argument("--reset", action="store_true", help="Remove routing.json overrides and revert to .env.")
    parser.add_argument("--show", action="store_true", help="Print current routing configuration.")
    args = parser.parse_args(argv)

    def _parse_arg(val: str) -> list[str]:
        low = val.strip().lower()
        if low in ("all", "any", "none", "clear", ""):
            return []
        return parse_ordered_account_list(val)

    changed = False
    if args.reset:
        save_routing_overrides({})
        print(f"[OK] Routing overrides cleared ({ROUTING_FILE.name} removed); using .env defaults.")
        changed = True
    else:
        overrides = load_routing_overrides()
        if args.ide is not None:
            overrides["ide_include"] = _parse_arg(args.ide)
            changed = True
        if args.ide_exclude is not None:
            overrides["ide_exclude"] = _parse_arg(args.ide_exclude)
            changed = True
        if args.api is not None:
            overrides["api_include"] = _parse_arg(args.api)
            changed = True
        if args.api_exclude is not None:
            overrides["api_exclude"] = _parse_arg(args.api_exclude)
            changed = True

        if changed:
            save_routing_overrides(overrides)
            print(f"[OK] Live routing updated in {ROUTING_FILE} (takes effect immediately without restart).")

    routing = get_effective_routing()
    overrides_now = load_routing_overrides()
    source_tag = f"live ({ROUTING_FILE.name})" if overrides_now else ".env defaults"
    print(f"[ROUTING CONFIG] Source: {source_tag}")
    print(f"  IDE include : {', '.join(sorted(routing['ide_include'])) or '(all)'}")
    print(f"  IDE exclude : {', '.join(sorted(routing['ide_exclude'])) or '(none)'}")
    print(f"  API include : {', '.join(sorted(routing['api_include'])) or '(all)'}")
    print(f"  API exclude : {', '.join(sorted(routing['api_exclude'])) or '(none)'}")
    print_routing_summary()


def cmd_remove(name: str) -> None:
    accounts = load_accounts()
    filtered = [a for a in accounts if a.get("name") != name]
    if len(filtered) == len(accounts):
        print(f"[WARN] Account '{name}' not found.")
        return
    save_accounts(filtered)
    print(f"[OK] Account '{name}' removed.")


def cmd_test() -> None:
    accounts = load_accounts()
    if not accounts:
        print("[WARN] No accounts available to test.")
        return

    print("[INFO] Validating accounts via Google Cloud Code API...\n")
    for a in accounts:
        name = a.get("name")
        email = a.get("email", "no-email")
        print(f"Testing [{name}] ({email})... ", end="", flush=True)

        token = ensure_valid_token(a, persist=False)
        if not token:
            print("FAILED (Token refresh failed)")
            continue

        if a.get("access_token"):
            def _sync_tok(acc_disk, src=a):
                acc_disk["access_token"] = src.get("access_token", "")
                acc_disk["expires_at"] = src.get("expires_at", 0)
                if src.get("email"):
                    acc_disk["email"] = src["email"]
            _update_account_on_disk(name, _sync_tok)

        test_url = f"{UPSTREAM_URL}/v1internal:loadCodeAssist"
        req = urllib.request.Request(
            test_url,
            headers={
                "Authorization": f"Bearer {token}",
                "User-Agent": "antigravity/1.107.0 darwin/arm64",
                "Content-Type": "application/json",
            },
            data=json.dumps({
                "metadata": {
                    "ideType": "IDE_UNSPECIFIED",
                    "platform": "PLATFORM_UNSPECIFIED",
                    "pluginType": "GEMINI",
                }
            }).encode("utf-8"),
        )

        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
                val_url = extract_validation_url(data)
                if val_url:
                    _update_account_on_disk(
                        name,
                        lambda acc_disk, u=val_url: acc_disk.update({
                            "cooldown_reason": "verification",
                            "validation_url": u,
                        }),
                    )
                    print(f"VERIFY REQUIRED (run: python3 account_manager.py verify {name})")
                elif resp.status == 200:
                    print("OK (HTTP 200)")
                else:
                    print(f"WARN (HTTP {resp.status})")
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="ignore")
            if e.code == 429:
                print("FAILED (HTTP 429 Quota Exceeded)")
            elif e.code == 403:
                val_url = extract_validation_url(err_body)
                if val_url:
                    _update_account_on_disk(
                        name,
                        lambda acc_disk, u=val_url: acc_disk.update({
                            "cooldown_reason": "verification",
                            "validation_url": u,
                        }),
                    )
                    print(f"VERIFY REQUIRED (run: python3 account_manager.py verify {name})")
                else:
                    print("FAILED (HTTP 403)")
            else:
                print(f"FAILED (HTTP {e.code})")
        except Exception as e:
            print(f"FAILED ({e})")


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


def _clear_cooldown_fields(acc: dict) -> None:
    acc["cooldown_until"] = 0
    acc.pop("cooldown_reason", None)
    acc.pop("validation_url", None)


def _update_account_on_disk(name: str, updater) -> None:
    accounts = load_accounts()
    for acc in accounts:
        if acc.get("name") == name:
            updater(acc)
            save_accounts(accounts)
            return


def _probe_account_verification(account: dict) -> tuple[str, Optional[str]]:
    token = ensure_valid_token(account, persist=True)
    if not token:
        return "token_error", None

    headers = {
        "Authorization": f"Bearer {token}",
        "User-Agent": "antigravity/1.107.0 darwin/arm64",
        "Content-Type": "application/json",
    }

    project = "aicode-consumers"
    ineligible_url: Optional[str] = None

    lc_req = urllib.request.Request(
        f"{UPSTREAM_URL}/v1internal:loadCodeAssist",
        headers=headers,
        data=json.dumps({
            "metadata": {
                "ideType": "IDE_UNSPECIFIED",
                "platform": "PLATFORM_UNSPECIFIED",
                "pluginType": "GEMINI",
            }
        }).encode("utf-8"),
    )
    try:
        with urllib.request.urlopen(lc_req, timeout=10) as resp:
            lc_data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            project = lc_data.get("cloudaicompanionProject") or project
            ineligible_url = extract_validation_url(lc_data)
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        if e.code == 403:
            return "verify_required", extract_validation_url(err_body)
        if e.code == 429:
            return "quota_exceeded", err_body[:200]
        return "error", f"HTTP {e.code}"
    except Exception as e:
        return "error", str(e)

    gen_payload = {
        "model": "gemini-3.1-flash-lite",
        "project": project,
        "request": {
            "contents": [{"role": "user", "parts": [{"text": "ping"}]}],
            "generationConfig": {"maxOutputTokens": 1},
        },
    }
    gen_req = urllib.request.Request(
        f"{UPSTREAM_URL}/v1internal:generateContent",
        headers=headers,
        data=json.dumps(gen_payload).encode("utf-8"),
    )
    try:
        with urllib.request.urlopen(gen_req, timeout=15) as resp:
            if resp.status == 200:
                return "ok", None
            return "error", f"HTTP {resp.status}"
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        if e.code == 403:
            return "verify_required", extract_validation_url(err_body) or ineligible_url
        if e.code == 429:
            if ineligible_url:
                return "verify_required", ineligible_url
            return "quota_exceeded", err_body[:200]
        if ineligible_url:
            return "verify_required", ineligible_url
        return "error", f"HTTP {e.code}"
    except Exception as e:
        if ineligible_url:
            return "verify_required", ineligible_url
        return "error", str(e)


def cmd_verify(name: Optional[str] = None) -> None:
    accounts = load_accounts()
    if not accounts:
        print("[INFO] Account pool is empty.")
        return

    if name:
        target = next((a for a in accounts if a.get("name") == name), None)
        if not target:
            print(f"[ERROR] Account '{name}' not found.")
            return
        targets = [target]
    else:
        targets = [
            a for a in accounts
            if a.get("cooldown_reason") == "verification" or a.get("validation_url")
        ]
        if not targets:
            print("[INFO] No accounts are currently flagged for verification.")
            print("       Specify an account explicitly: python3 account_manager.py verify <name>")
            return

    for acc in targets:
        acc_name = acc.get("name", "unknown")
        email = acc.get("email") or "unknown email"
        print(f"\n[INFO] Probing account '{acc_name}' ({email})...")

        state, info = _probe_account_verification(acc)

        if state == "ok":
            _update_account_on_disk(acc_name, _clear_cooldown_fields)
            print(f"[OK] Account '{acc_name}' is already verified and active.")
            continue

        if state == "quota_exceeded":
            def _mark_quota(a):
                a["cooldown_reason"] = "quota"
                a.pop("validation_url", None)
            _update_account_on_disk(acc_name, _mark_quota)
            print(f"[OK] Verification is clear for '{acc_name}', though quota is currently exceeded (HTTP 429).")
            continue

        if state == "token_error":
            print(f"[ERROR] Could not refresh token for '{acc_name}'. Run: python3 account_manager.py login {acc_name}")
            continue

        if state != "verify_required":
            print(f"[WARN] Unexpected probe result for '{acc_name}': {state} ({info})")
            continue

        val_url = info or acc.get("validation_url")
        if not val_url:
            print(f"[ERROR] HTTP 403 returned for '{acc_name}', but no verification URL was found in the response.")
            continue

        def _save_url(a, url=val_url):
            a["cooldown_reason"] = "verification"
            a["validation_url"] = url
        _update_account_on_disk(acc_name, _save_url)

        print(f"\n[ACTION REQUIRED] Verification needed for '{acc_name}' ({email})")
        print(f"                  Make sure your browser is signed into {email}.")
        print(f"                  Verification URL:\n{val_url}\n")
        print("[INFO] Opening verification URL in your default browser...")
        webbrowser.open(val_url)

        while True:
            try:
                choice = input(
                    "Complete verification (e.g. scan QR), then press [Enter] to confirm "
                    "('o' to re-open link, 'q' to skip): "
                ).strip().lower()
            except (EOFError, KeyboardInterrupt):
                print("\n[INFO] Verification paused.")
                return

            if choice == "q":
                print(f"[INFO] Skipped '{acc_name}'.")
                break
            if choice == "o":
                webbrowser.open(val_url)
                continue

            print(f"[INFO] Re-checking '{acc_name}'...")
            new_state, new_info = _probe_account_verification(acc)
            if new_state == "ok":
                _update_account_on_disk(acc_name, _clear_cooldown_fields)
                print(f"[OK] Account '{acc_name}' verified and reactivated.")
                break
            elif new_state == "quota_exceeded":
                def _clear_verify_keep_quota(a):
                    a["cooldown_reason"] = "quota"
                    a.pop("validation_url", None)
                _update_account_on_disk(acc_name, _clear_verify_keep_quota)
                print(f"[OK] Account '{acc_name}' verified! Note: quota is currently exceeded (HTTP 429).")
                break
            elif new_state == "verify_required":
                if new_info:
                    val_url = new_info
                    _update_account_on_disk(acc_name, lambda a, u=val_url: a.update({"validation_url": u, "cooldown_reason": "verification"}))
                print("[WARN] Still requires verification. Complete the check in the browser for the right Google account.")
            else:
                print(f"[WARN] Check returned {new_state} ({new_info}).")


def cmd_reset_cooldown(name: Optional[str] = None) -> None:
    accounts = load_accounts()
    updated = False
    for acc in accounts:
        if name is None or acc.get("name") == name:
            _clear_cooldown_fields(acc)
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
  python3 account_manager.py list               - List all registered accounts and status
  python3 account_manager.py test               - Validate API token connectivity for all accounts
  python3 account_manager.py verify [name]      - Open Google verification link and reactivate account
  python3 account_manager.py reset [name]       - Reset cooldown for one or all accounts
  python3 account_manager.py remove <name>      - Remove account from pool
  python3 account_manager.py route [options]    - Show or switch IDE/API account routing live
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
    elif cmd == "verify":
        target_acc = sys.argv[2] if len(sys.argv) > 2 else None
        cmd_verify(target_acc)
    elif cmd in ("reset", "reset-cooldown"):
        target_acc = sys.argv[2] if len(sys.argv) > 2 else None
        cmd_reset_cooldown(target_acc)
    elif cmd == "remove" and len(sys.argv) > 2:
        cmd_remove(sys.argv[2])
    elif cmd == "test":
        cmd_test()
    elif cmd == "route":
        cmd_route(sys.argv[2:])
    elif cmd == "configure-ide":
        cmd_configure_ide()
    elif cmd == "unconfigure-ide":
        cmd_unconfigure_ide()
    else:
        print_help()
