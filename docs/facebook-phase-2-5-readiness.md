# Facebook Phase 2.5 validation and deployment readiness

Status: isolated staging deployment validated on 19 December 2026. No production deployment, Meta upload, app linking, review submission or Phase 3 gameplay is authorised.

## Regression audit

The central `User`/`Player` design remains compatible with nullable email and password fields. Website registration still validates and stores email, phone and a password hash. Password login safely fails for a null hash. Password recovery requires an email lookup and a saved phone, so an external-only account is not silently recoverable through the website flow. Admin serialization/search, rankings, matchmaking, tournament display and reports tolerate null contacts. OpenWA notices skip accounts without a valid phone, and PWA match-chat subscriptions are opt-in records rather than email-dependent.

Compatibility safeguards added in Phase 2.5:

- External-only accounts are rejected by the shared cash-eligibility service, covering real tournament entry, wallet top-up and withdrawal.
- Paid-plan purchase performs the same independent service-layer check.
- Account UI shows “Not provided (platform account)” and paid plans as unavailable.
- Facebook sessions cannot mutate tournament routes while `FACEBOOK_GAMEPLAY_ENABLED=false`.
- Multiplayer Socket.IO rejects Facebook sessions until the Phase 3 flag is enabled.
- `BACKGROUND_SCHEDULER_ENABLED=false` permits an isolated staging web service without production tournament/turn sweeps.

A linked pre-existing website account retains its password and eligible website features when authenticated through the normal website flow. The Facebook client remains free-only.

## Migration 016 validation

The migration uses MySQL/MariaDB-compatible `ALTER TABLE ... MODIFY COLUMN`, `AUTO_INCREMENT`, `DATETIME(6)`, foreign keys, unique constraints and indexes. MySQL permits multiple `NULL` values in a unique email index. Automated schema-contract tests create representative users, wallets and transactions, verify their values and relationships, create multiple null-email users, and reject a duplicate external identity.

The migration was rehearsed against the isolated MySQL 8 staging database on 19 December 2026. A pre-migration logical backup was retained with its SHA-256 checksum, Alembic advanced to `20261217_facebook_instant`, all four Facebook integration tables were present, the existing user/tournament counts were preserved, and the post-migration application smoke test passed. This staging execution supplements rather than replaces the SQLite contract tests.

### Backup and migration rehearsal

1. Create a new staging database and least-privilege staging database user.
2. Load synthetic records or a fully anonymised/minimised production-shaped fixture.
3. Record row counts/checksums and selected synthetic balances and password hashes.
4. Take a consistent logical backup and verify it restores into a second empty database.
5. Stop staging writes, apply migration 016 and capture complete client output.
6. Inspect nullability, constraints, indexes and foreign keys through information schema.
7. Re-run checksums and focused tests; existing hashes, contacts, balances and relationships must be unchanged.
8. Test two null-email accounts, one Facebook identity, duplicate identity rejection, deletion requests and session revocation.

### Failure and rollback

MySQL DDL may auto-commit, so rollback must not rely on one transaction. If verification fails, keep the application stopped, preserve the failed database for diagnosis and restore the verified pre-migration backup into a clean database. Point staging to the restored database and rerun read-only verification. A manual down migration is safe only when no null credentials or required external records exist: drop `external_platform_sessions`, `external_auth_challenges`, `account_deletion_requests`, then `external_identities`; restore non-null credentials for every user; only then change email/password columns back to `NOT NULL`. Backup restoration is preferred.

## Facebook security review

The shell uses SDK 8.0, `initializeAsync`, loading progress, authentication before `startGameAsync`, and `getSignedPlayerInfoAsync`. `fbapp-config.json` is at bundle root. The server validates HMAC-SHA256 signed requests, issue time, application secret, a server-signed one-time challenge and the signed payload nonce. Raw player IDs are not stored. Opaque platform tokens are stored only as SHA-256 digests, expire, and are revoked on deletion.

Outstanding security decisions:

- The versioned identity-hash key has been implemented independently of the Meta App Secret. The migration and private environment configuration still need deployment and verification. See the identity-key section in the Phase 1–2 operations guide.
- Existing-account linking prevents reassignment, but the complete Meta-container-to-website hand-off has not been proven with a test user. The client labels it unavailable until tested.
- Phase 3 Socket.IO uses a short-lived signed ticket tied to the revocable Facebook platform session and one assigned game room. Meta-device reconnect and expiry still require staging verification.
- Exact Meta framing/CORS origins, cross-play eligibility, permissions/capabilities and identity-overlay behaviour require dashboard/container verification.
- The deletion callback must be exercised with a Meta test user.

## Responsive validation matrix

Required views are Privacy, Terms, Data Deletion, deletion status, loading, registration, linking and error/recovery at 320, 360, 390, 430, 768 and desktop. Local-only `?preview=loading|registration|linking|error|lobby` states make hidden client states testable without fabricating Meta authentication. Screenshot evidence and measured overflow results must be recorded after browser execution; source/CSS inspection alone is not visual verification.

Executed locally on 18 December 2026 with Microsoft Edge's Chromium renderer and the isolated `instance/phase25_ui.db` fixture. `tools/phase25_responsive_audit.py` uses a same-origin frame at the exact requested CSS dimensions so Windows' minimum browser-window width cannot invalidate narrow-viewport results. The local audit proxy removes the unavailable Meta SDK script and rewrites the production logo URL only in its temporary response; application files and runtime responses are not modified.

- Views: Privacy, Terms, Data Deletion, deletion status, loading, registration, linking and error/recovery.
- CSS viewports: 320Ã—568, 360Ã—640, 390Ã—844, 430Ã—932, 768Ã—1024 and 1440Ã—1000.
- Result: 48/48 rendered checks passed with no horizontal document overflow and no interactive control outside the usable width.
- Visual inspection: headings and policy text wrap correctly; legal navigation remains reachable; registration/linking controls remain reachable by ordinary vertical scrolling; and no sticky or fixed element obscures the content.
- Machine-readable evidence: `artifacts/phase2_5_ui/responsive-audit.json`.
- Screenshot evidence: `artifacts/phase2_5_ui/verified-<view>-<viewport>.png` and six `contact-sheet-<viewport>.jpg` files.

This local rendering proves the responsive layouts and preview states, not Meta-container behaviour. The real SDK, identity overlay, safe areas and dashboard framing still require the assigned Meta test devices before release.

## Isolated staging design

Use the files under `deploy/staging/`. Recommended starting allocation is 1–2 vCPU and 2 GB RAM if MySQL/Redis share a test VPS, or 1 vCPU/1 GB for the web service when data services are separate. The deployed service uses one Gunicorn gevent-websocket worker on loopback port 8011 with an isolated database, Redis service/port, Unix account, environment and logs. Production jobs, cash, MojaPOS, withdrawals, OpenWA and Web Push remain off.

Deployment evidence recorded on 19 December 2026: DNS and a trusted TLS certificate are active for `staging.umshova.games`; the release is under `/srv/umshova-staging`; the environment is mode `0600`; the isolated MySQL migration and smoke check passed; systemd is enabled and active; Nginx redirects HTTP to HTTPS; the legal pages, Facebook diagnostic shell and local 512px logo return 200; the Facebook challenge returns 200 with `no-store`; and preflight/challenge CORS allows the exact configured Facebook shield origin. The Meta App Secret was entered interactively on the VPS and was not copied into project files or deployment evidence.

## Meta dashboard checklist

- Confirm `uMshova Dealuxe 3`, App ID `1761906885717197`, and verified-business ownership.
- Development app domain: `staging.umshova.games`; production remains `umshova.games`.
- Website URL if required: `https://staging.umshova.games/instant-games/facebook/`.
- Privacy: `https://staging.umshova.games/privacy-policy`.
- Terms: `https://staging.umshova.games/terms-of-service`.
- Deletion instructions: `https://staging.umshova.games/data-deletion`.
- Deletion callback: `https://staging.umshova.games/api/platform/facebook/data-deletion-callback`.
- Do not invent a namespace; retain the existing dashboard value only if required.
- Network Enabled Zero Permissions is the target; request no additional permission without a verified requirement/review path.
- Upload only through the development-build flow; keep `fbapp-config.json` at ZIP root and do not publish.
- Copy only exact Meta HTTPS origins into CSP/CORS; no wildcards.
- Use assigned Meta test users, not customer accounts.
- Keep cross-play, creation and gameplay off pending eligibility approval and Phase 3 testing.

Dashboard labels can change. Confirm each item against current official Meta documentation immediately before configuration.

## Development bundle

Generate the bundle from `instant_games/facebook/`. `config.js` contains the non-secret staging API origin. The ZIP root must contain `fbapp-config.json`, `index.html`, `styles.css`, `config.js`, `app.js` and `disabled.html`. Scan it for secrets and production credentials before any authorised upload.

Local bundle rebuilt on 19 December 2026 at `artifacts/facebook-instant-games-phase2.5.zip`. The ZIP root contains exactly the six required files, the source scan found no secret-like configuration values, and the SHA-256 checksum is `39D7481D3CB4E4AC34CD80DD605A709BE43AD61546E5F5B44E95A7C6E8020763`. This artifact has not been uploaded or published.

Stage 3 lobby bundle prepared at `artifacts/facebook-instant-games-phase3.zip`. Its SHA-256 checksum is `EFF526EB27000EC4D21C139270489432187D74C65A42F3F837B2556A2AC7731A`. It has not been uploaded or published.

Stage 3 match-launch bundle prepared at `artifacts/facebook-instant-games-phase3-match-launch.zip`. Its SHA-256 checksum is `C33FC3E7EFC49AB041C6EE11355EB4BB3EC7AE9E5BE6F840C5ADA5E6D88F519A`. The ZIP root contains the same six required public files and the source scan found no secret-like values. It has not been uploaded or published.

## Phase 3 plan

### Slice 1 — free tournament lobby

Implemented and deployed to isolated staging on 19 December 2026:

- Revocable Facebook platform-session bearer tokens protect the dedicated tournament list and join endpoints; browser cookies are not trusted for these operations.
- Eligibility is fail-closed to open/running standard tournaments with zero entry fee, zero prize pool, no prize schedule and no promotional funding.
- The Instant Games lobby renders eligible tournaments and provides refresh and idempotent free-join controls. Paid entry, prizes, deposits, withdrawals and Facebook tournament creation remain disabled.
- One staging-only `Facebook Free Test Table` was seeded idempotently for the Meta test flow.
- The lobby passed rendered checks at 320, 360, 390, 430, 768 and 1440 CSS pixels with no horizontal overflow or clipped controls. Evidence is under `artifacts/phase3_ui/`.

### Slice 2 — bracket, assignment and authenticated match launch

Implemented locally on 19 December 2026; staging deployment and Meta-device verification are pending:

- Filling the final seat of an eligible free table locks it and reuses the existing single-elimination bracket builder and real `TournamentMatch` records.
- The dedicated Facebook API exposes only the authenticated player's current assignment and launches only a free match assigned to that user.
- Match launch reuses the existing `GameManager`, Redis-backed game state, tournament room creation and server-authoritative game actions.
- The long-lived platform bearer is never placed in the play URL. Launch returns a separate two-minute signed Socket.IO ticket scoped to the assigned room; the framed game client removes it from the fragment immediately after reading it.
- Socket reconnect and game actions enforce the ticket's room scope, while platform-session expiry, revocation, linked identity status and active-user status remain authoritative.
- The framed match surface passed rendered checks at 320, 360, 390, 430, 768 and 1440 CSS pixels with exact viewport height, no horizontal overflow and no clipped controls. Evidence is under `artifacts/phase3_game_ui/`.
- The focused integration suite covers four Facebook identities filling a table, bracket creation, match assignment, real room launch, authenticated Socket.IO connection and masked game-state reconnect.

Platform-origin/visibility schema metadata, Facebook tournament creation, richer tournament UI/icons and full Meta-device gameplay remain follow-on Stage 3 work.

### Staging multiplayer exercise while Meta tester access is unavailable

The browser-only staging test uses a separate synthetic identity scope, existing revocable platform sessions and the same tournament, bracket and room-ticket APIs. It does not assert successful Meta authentication.

1. Deploy the updated server and browser assets to the isolated staging release. Keep payment, withdrawal and notification features off.
2. Set `FACEBOOK_STAGING_TEST_ENABLED=true` only in the staging service environment, with the existing gameplay and cross-play development flags enabled.
3. From the staging release, using its virtual environment and loaded service environment, run `python -m tools.staging_provision_multiplayer_test`. Each run creates four fresh identities and one four-seat free tournament. The command displays four private access codes. Distribute each code individually to its assigned tester.
4. Open `https://staging.umshova.games/instant-games/facebook/?staging_test=1` on four separate browser/device sessions. Enter one assigned code per session and join the newly provisioned tournament.
5. After the fourth seat fills, verify the two semifinal assignments, launch both rooms, play turns, disconnect and reconnect, and complete the final. Check the existing bracket and Dealuxe Live views as well.
6. Disable `FACEBOOK_STAGING_TEST_ENABLED` and restart staging after the exercise. Existing synthetic bearer sessions and new socket tickets are rejected when the flag is disabled. Preserve the test records for diagnosis.

Deployed to isolated staging on 21 December 2026 at `/srv/umshova-staging/releases/20261221-multiplayer-test-3tbc3m`. The previous release is retained at `/srv/umshova-staging/releases/20261219-stage3-match-launch`. HTTPS sign-in and eligible tournament discovery passed for all four provisioned synthetic identities. `Multiplayer Test 44b3f380` was confirmed open with zero of four seats occupied. Access codes are kept out of the repository. The human multiplayer exercise remains pending. The local sign-in preview passed all six responsive widths, with screenshot and overflow evidence under `artifacts/phase3_staging_test_ui/`.

Tech Xolutions subsequently reported successful completion of the four-player staging exercise. The next local release makes Arena the primary Facebook match action, retains the existing bracket-game surface, and offers switching from the game toolbar. The two modes share the same room and server-authoritative game state. Arena snapshots require a room-scoped ticket, and the parent client refreshes this ticket using its revocable platform session. The compact platform-specific Arena layout reserves space for the cards, table, touch controls and branding. Players can select a card directly or use the existing browse/select controls.

Local verification: 14 Facebook integration and Live tournament tests passed, including room isolation, private-hand masking, ticket renewal, and Arena reconnection. A subsequent focused test passed a real Arena move and rejected reuse of its turn token. Browser rendering passed six widths for the assigned-match lobby, Arena using an authenticated synthetic room state with the outer toolbar height reserved, and the outer toolbar itself. The screenshot proxy omits Socket.IO for the Arena capture; the Socket.IO action and connection checks run separately in the automated integration test. Evidence is under `artifacts/phase3_facebook_view_choice_ui/`, `artifacts/phase3_facebook_arena_ui/` and `artifacts/phase3_facebook_toolbar_ui/`. The staging browser/device exercise for switching views during a match is still required. Deployment assets are `artifacts/stage3-arena-default-server.tar.gz` and `artifacts/facebook-instant-games-phase3-arena-default.zip`.

Tournament card refinement: the lobby now shows self-contained trophy, player, level, card and match icons, a status indicator, seat progress for open/waiting tournaments and the assigned opponent for ready matches. Arena remains the primary action. Open, joined and assigned cards each passed the six-width responsive matrix (18 checks). Evidence is under `artifacts/phase3_tournament_card_open_ui/`, `artifacts/phase3_tournament_card_joined_ui/` and `artifacts/phase3_tournament_card_assigned_ui/`. The superseding staging package is `artifacts/stage3-arena-cards-server.tar.gz` and the development ZIP is `artifacts/facebook-instant-games-phase3-arena-cards.zip`.

Deployed the combined Arena and card update to isolated staging on 21 December 2026 at `/srv/umshova-staging/releases/20261221-arena-cards-nkpP0R`, retaining `/srv/umshova-staging/releases/20261221-multiplayer-test-3tbc3m` for rollback. HTTPS verification confirmed all four existing synthetic tester accounts authenticate and discover the new `Arena & Bracket Test` tournament with four empty seats. Unauthenticated Arena state access returned 401, the new client and CSS were served, and staging and both production services were active. The human mode-switch and gameplay exercise is pending. All generated screenshots and deployment artifacts are Git-ignored.

1. Add platform origin/visibility metadata to tournaments, participants and creation audits through a migration.
2. Add read-only Facebook lobby routes that filter to eligible public free tournaments.
3. Extend existing create/join services; require cross-play, creation permission, free entry and public visibility.
4. Add bearer-token HTTP/Socket.IO authentication using `ExternalPlatformSession`, expiry, revocation and scoped room/tournament claims.
5. Modify multiplayer connect/join/reconnect handlers while retaining room membership and server-authoritative game checks.
6. Reuse `GameManager`/Redis state; add cross-worker revocation and replay/idempotency tests.
7. Preserve tournament progression/rankings while excluding private, cash or ineligible events from Facebook discovery.
8. Gate OpenWA announcements behind existing and Facebook flags, consent, public/free eligibility and deduplication.
9. Reuse live-broadcast masking and central game state.
10. Run website/PWA/Meta device matrices before enabling gameplay or cross-play.
