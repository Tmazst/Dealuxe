#!/usr/bin/env bash
set -euo pipefail
umask 077

base=/srv/umshova-staging
service=dealuxe-staging.service
archive=/root/stage3-arena-cards-server.tar.gz
previous=$(readlink -f "$base/current")
case "$previous" in "$base/releases/"*) ;; *) exit 1 ;; esac
test -f "$previous/.env" && test ! -L "$previous/.env"
for setting in APP_ENV=staging REAL_MONEY_ENABLED=false OPENWA_ENABLED=false BACKGROUND_SCHEDULER_ENABLED=false FACEBOOK_INSTANT_GAMES_ENABLED=true FACEBOOK_GAMEPLAY_ENABLED=true FACEBOOK_CROSSPLAY_ENABLED=true FACEBOOK_STAGING_TEST_ENABLED=true; do
    grep -Fxq "$setting" "$previous/.env" || { echo "Missing required staging setting: $setting"; exit 1; }
done
systemctl is-active --quiet "$service"
test "$(sha256sum "$archive" | cut -d ' ' -f1)" = 622b2ac572f843401a7b88da2cb31b45e0d2b4b03352e99cb5bcee57afcc91d4

release=$(mktemp -d "$base/releases/$(date -u +%Y%m%d)-arena-cards-XXXXXX")
cp -a "$previous/." "$release/"
tar --no-same-owner -xzf "$archive" -C "$release"
while IFS= read -r file; do
    chown dealuxe-staging:dealuxe-staging "$release/$file"
    chmod 644 "$release/$file"
done < <(tar -tzf "$archive")
chown --reference="$previous" "$release"
chmod --reference="$previous" "$release"
"$base/venv/bin/python" -m py_compile "$release/controllers/platform_integration_controller.py" "$release/services/live_broadcast_service.py" "$release/tools/staging_seed_arena_retest.py"

switch_release() {
    ln -s "$1" "$base/.current-arena-cards-$$"
    mv -Tf "$base/.current-arena-cards-$$" "$base/current"
}
rollback() {
    echo "Staging verification failed; restoring $previous"
    switch_release "$previous"
    systemctl restart "$service"
}
switch_release "$release"
if ! systemctl restart "$service"; then rollback; exit 1; fi
healthy=false
for attempt in $(seq 1 20); do
    if systemctl is-active --quiet "$service" &&
        curl -fsS --max-time 5 https://staging.umshova.games/instant-games/facebook/app.js | grep 'tournamentIcon' >/dev/null &&
        curl -fsS --max-time 5 https://staging.umshova.games/instant-games/facebook/ | grep 'switch-game-view' >/dev/null; then
        healthy=true
        break
    fi
    sleep 2
done
if test "$healthy" != true; then rollback; exit 1; fi
echo "Active staging release: $release"
echo "Previous staging release: $previous"

cd "$release"
result_file=$(mktemp /root/umshova-arena-retest-XXXXXX)
if ! runuser -u dealuxe-staging -- env APP_ENV=staging "$base/venv/bin/python" -m tools.staging_seed_arena_retest > "$result_file" 2>&1; then
    echo "Staging retest seed failed; diagnostic output stored in $result_file"
    exit 1
fi
grep '^Tournament:' "$result_file"
