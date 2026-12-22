"""Atomically apply non-secret Phase 2.5 staging safety settings."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import tempfile


SETTINGS = {
    "APP_ENV": "staging",
    "BACKGROUND_SCHEDULER_ENABLED": "false",
    "BROWSER_SECURITY_HEADERS_MODE": "enforce",
    "CASH_PRIZES_ENABLED": "false",
    "CASH_WITHDRAWALS_VERIFIED": "false",
    "CSP_SECURITY_MODE": "enforce",
    "CSRF_SECURITY_MODE": "enforce",
    "DATABASE_SCHEMA_MODE": "verify",
    "FACEBOOK_ALLOWED_ORIGINS": (
        "https://shield-apps-1761906885717197.apps.fbsbx.com,"
        "https://apps-1761906885717197.apps.fbsbx.com"
    ),
    "FACEBOOK_APP_ID": "1761906885717197",
    "FACEBOOK_CROSSPLAY_ENABLED": "true",
    "FACEBOOK_FRAME_ANCESTORS": (
        "https://www.facebook.com,https://web.facebook.com,"
        "https://shield-apps-1761906885717197.apps.fbsbx.com,"
        "https://apps-1761906885717197.apps.fbsbx.com"
    ),
    "FACEBOOK_GAMEPLAY_ENABLED": "true",
    "FACEBOOK_INSTANT_GAMES_ENABLED": "true",
    "FACEBOOK_OPENWA_ANNOUNCEMENTS_ENABLED": "false",
    "FACEBOOK_REGISTRATION_ENABLED": "true",
    "FACEBOOK_TOURNAMENT_CREATION_ENABLED": "false",
    "MATCH_CHAT_PUSH_PRIVATE_KEY": "",
    "MATCH_CHAT_PUSH_PUBLIC_KEY": "",
    "MATCH_CHAT_PUSH_SUBJECT": "",
    "MOJAPOS_MOCK_MODE": "true",
    "OPENWA_ENABLED": "false",
    "OPENWA_REGISTRATION_CODES_ENABLED": "false",
    "OPENWA_TOURNAMENT_BROADCASTS_ENABLED": "false",
    "OPENWA_WALLET_NOTIFICATIONS_ENABLED": "false",
    "PAID_TOURNAMENT_ENTRY_ENABLED": "false",
    "PUBLIC_APP_URL": "https://staging.umshova.games",
    "REAL_MONEY_ENABLED": "false",
    "REDIS_GAME_STATE_SECURITY_MODE": "enforce",
    "REQUEST_SECURITY_MODE": "enforce",
    "REQUEST_SECURITY_TRUSTED_ORIGINS": "https://staging.umshova.games",
    "SESSION_COOKIE_SAMESITE": "Lax",
    "SESSION_COOKIE_SECURE": "true",
    "SESSION_COOKIE_SECURITY_MODE": "enforce",
    "SESSION_ROTATION_MODE": "enforce",
    "SOCKETIO_ALLOWED_ORIGINS": "https://staging.umshova.games",
    "TOURNAMENT_PRIZE_SCHEDULES_ENABLED": "false",
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", required=True, type=Path)
    parser.add_argument("--backup", required=True, type=Path)
    args = parser.parse_args()
    env_file = args.env_file.expanduser().resolve()
    backup = args.backup.expanduser().resolve()
    if not env_file.is_file():
        raise FileNotFoundError("Staging environment file was not found")
    if backup.exists():
        raise FileExistsError("Refusing to overwrite the environment backup")
    shutil.copy2(env_file, backup)
    os.chmod(backup, 0o600)

    seen = set()
    output = []
    for line in env_file.read_text(encoding="utf-8").splitlines():
        candidate = line.strip()
        key = candidate.split("=", 1)[0] if "=" in candidate else ""
        if key in SETTINGS:
            if key not in seen:
                output.append(f"{key}={SETTINGS[key]}")
                seen.add(key)
            continue
        output.append(line)
    if output and output[-1]:
        output.append("")
    output.append("# Facebook Instant Games Phase 2.5 staging safety gates")
    for key in sorted(SETTINGS):
        if key not in seen:
            output.append(f"{key}={SETTINGS[key]}")
    output.append("")

    temporary_name = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=env_file.parent,
            prefix=".env.phase25-", delete=False,
        ) as temporary:
            temporary_name = temporary.name
            temporary.write("\n".join(output))
        os.chmod(temporary_name, 0o600)
        os.replace(temporary_name, env_file)
    finally:
        if temporary_name:
            Path(temporary_name).unlink(missing_ok=True)
    print(json.dumps({
        "backup": str(backup),
        "env_file": str(env_file),
        "facebook_app_secret_present": any(
            line.startswith("FACEBOOK_APP_SECRET=") and line.split("=", 1)[1].strip()
            for line in output
        ),
        "updated_keys": sorted(SETTINGS),
    }, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
