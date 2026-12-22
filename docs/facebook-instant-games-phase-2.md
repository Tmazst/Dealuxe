# Facebook Instant Games Phase 1–2 operations guide

Status: local foundation only. Do not enable, upload, publish, or submit for Meta review until the checks below are completed.

## Runtime configuration

Keep every integration flag disabled until staging verification succeeds. Store the Meta App Secret only in the server's environment/secret manager; never place it in the bundle, Git, logs, or the admin page.

```dotenv
FACEBOOK_INSTANT_GAMES_ENABLED=false
FACEBOOK_APP_ID=1761906885717197
FACEBOOK_APP_SECRET=
FACEBOOK_IDENTITY_HASH_KEY=
FACEBOOK_LEGACY_IDENTITY_HASH_KEY=
FACEBOOK_REGISTRATION_ENABLED=false
FACEBOOK_CROSSPLAY_ENABLED=false
FACEBOOK_TOURNAMENT_CREATION_ENABLED=false
FACEBOOK_OPENWA_ANNOUNCEMENTS_ENABLED=false
FACEBOOK_ALLOWED_ORIGINS=
FACEBOOK_FRAME_ANCESTORS=
FACEBOOK_AUTH_MAX_AGE_SECONDS=300
FACEBOOK_SESSION_LIFETIME_MINUTES=60
```

Use only exact HTTPS origins verified from the current Meta dashboard and documentation. Wildcards are rejected at startup. Do not copy guessed Facebook origins into production configuration.

### Identity hash key and App Secret rotation

Generate an independent, random 32-byte key as 64 hex characters (`openssl rand -hex 32`) for each environment. Set `FACEBOOK_IDENTITY_HASH_KEY` to that value; keep it stable, back it up securely and never expose it to the client. Continue using `FACEBOOK_APP_SECRET` for Meta signature and challenge verification.

Apply Alembic revision `20261222_facebook_identity_hash` before deploying the updated service. Existing identity rows receive version 1 automatically. If any real Facebook identities were created before the upgrade, set `FACEBOOK_LEGACY_IDENTITY_HASH_KEY` to the original App Secret that was used to hash those player IDs. Do not generate a replacement legacy key. Once a signed identity is authenticated, linked or receives a verified deletion callback, its existing row is upgraded to version 2. Synthetic staging identities use a separate app ID and are unaffected.

Keep the legacy key until every real Facebook identity has migrated, including revoked identities that may receive deletion callbacks. A read-only count of `external_identities` where `provider='facebook'`, `provider_app_id` matches the real app ID and `identity_hash_version=1` establishes whether migration is still pending. With legacy rows present, the service rejects unknown identities if the legacy key is missing. Only rotate `FACEBOOK_APP_SECRET` after preserving the legacy key; the stable version 2 key stays unchanged. If the identity key itself must rotate, plan a separate versioned migration rather than replacing it in place.

## Database

Back up the production database, stop write traffic, and apply `migrations/016_facebook_instant_games_foundation.sql`. It changes `users.email` and `users.password_hash` to nullable and creates the external identity and deletion-request tables. Confirm the production database engine and test rollback from backup first. Existing SQLite development databases need a table rebuild for the nullable changes; a fresh local/test database receives the correct schema from SQLAlchemy.

## Meta dashboard checklist

1. Confirm App ID `1761906885717197` and the Instant Games product belong to the intended verified business.
2. Set the public Privacy Policy, Terms of Service, and User Data Deletion URLs.
3. Configure the data-deletion callback as `https://umshova.games/api/platform/facebook/data-deletion-callback` and verify Meta's signed callback using a non-production test user.
4. Confirm the current SDK 8.0, Network Enabled Zero Permissions, bundle, navigation-menu, orientation, hosting, CSP, CORS, cross-play, and app-review requirements in the Meta dashboard.
5. Add only the exact Meta origins shown for this application to the allowlists.
6. Keep registration and all cross-play/tournament flags off until identity and policy tests pass.

## Bundle and web-server preparation

The uploadable files are the contents of `instant_games/facebook/`; `fbapp-config.json` must remain at the ZIP root. Do not ZIP the containing directory and do not upload this local build yet. The server-hosted diagnostic entry point is `/instant-games/facebook/`.

The Flask security layer relaxes framing only on the dedicated enabled shell and only for configured frame ancestors. Website, admin, wallet, and account routes retain their normal clickjacking protection. Review the reverse proxy before staging: any global `X-Frame-Options: SAMEORIGIN` or global `frame-ancestors 'self'` header must not be duplicated onto the dedicated shell, but must remain on every other route. The current checked-in Nginx file was not changed because production Meta origins are not yet verified.

## Staging sequence

1. Apply the migration to an isolated staging copy.
2. Configure the App Secret and exact origins in the staging secret store.
3. Enable only `FACEBOOK_INSTANT_GAMES_ENABLED` and `FACEBOOK_REGISTRATION_ENABLED` for Meta test users.
4. Verify a new passwordless registration, repeat sign-in, explicit existing-account link, duplicate-link rejection, nonce replay rejection, expiry, logout/revocation, deletion callback, and admin deletion completion.
5. Confirm Facebook sessions cannot reach deposits, withdrawals, payments, paid entry, cash prizes, or transferable balances.
6. Run browser checks in Facebook and Messenger containers on supported devices. Local tests cannot prove SDK identity, Meta overlays, container cookies, CORS, or review eligibility.
7. Leave cross-play, tournament creation, OpenWA announcements, and gameplay/Socket.IO work disabled; those belong to later approved phases.

## Rollback

Disable `FACEBOOK_INSTANT_GAMES_ENABLED`, restart the service, and revoke affected external identities. Restore from the verified pre-migration backup if schema rollback is required. Do not drop identity or deletion audit records ad hoc.
