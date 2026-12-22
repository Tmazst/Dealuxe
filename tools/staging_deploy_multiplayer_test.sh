#!/usr/bin/env bash
set -euo pipefail
umask 077

base=/srv/umshova-staging
service=dealuxe-staging.service
archive=/root/stage3-staging-multiplayer-test.tar.gz
previous=$(readlink -f "$base/current")
case "$previous" in "$base/releases/"*) ;; *) exit 1 ;; esac
test -f "$previous/.env" && test ! -L "$previous/.env"
for setting in APP_ENV=staging REAL_MONEY_ENABLED=false OPENWA_ENABLED=false BACKGROUND_SCHEDULER_ENABLED=false FACEBOOK_INSTANT_GAMES_ENABLED=true FACEBOOK_GAMEPLAY_ENABLED=true FACEBOOK_CROSSPLAY_ENABLED=true; do
    grep -Fxq "$setting" "$previous/.env" || { echo "Missing required staging setting: $setting"; exit 1; }
done
systemctl is-active --quiet "$service"
test "$(sha256sum "$archive" | cut -d ' ' -f1)" = 4db4c33cfe7d1e833a03dcd1cb58c032f8cfde058532d00deaadab0fa1fb149b

release=$(mktemp -d "$base/releases/$(date -u +%Y%m%d)-multiplayer-test-XXXXXX")
cp -a "$previous/." "$release/"
tar --no-same-owner -xzf "$archive" -C "$release"
for file in config.py controllers/platform_integration_controller.py services/facebook_instant_service.py security/browser_headers.py instant_games/facebook/index.html instant_games/facebook/app.js tools/staging_provision_multiplayer_test.py; do
    chown dealuxe-staging:dealuxe-staging "$release/$file"
    chmod 644 "$release/$file"
done
chown --reference="$previous" "$release"
chmod --reference="$previous" "$release"
sed -i '/^FACEBOOK_STAGING_TEST_ENABLED=/d' "$release/.env"
printf '\nFACEBOOK_STAGING_TEST_ENABLED=true\n' >> "$release/.env"
chown dealuxe-staging:dealuxe-staging "$release/.env"
chmod 600 "$release/.env"
"$base/venv/bin/python" -m py_compile "$release/config.py" "$release/controllers/platform_integration_controller.py" "$release/services/facebook_instant_service.py" "$release/security/browser_headers.py" "$release/tools/staging_provision_multiplayer_test.py"

switch_release() {
    local target=$1
    ln -s "$target" "$base/.current-multiplayer-test-$$"
    mv -Tf "$base/.current-multiplayer-test-$$" "$base/current"
}
rollback() {
    echo "Staging health check failed; restoring $previous"
    switch_release "$previous"
    systemctl restart "$service"
}
switch_release "$release"
if ! systemctl restart "$service"; then rollback; exit 1; fi
healthy=false
for attempt in $(seq 1 20); do
    if systemctl is-active --quiet "$service" && curl -fsS --max-time 5 https://staging.umshova.games/instant-games/facebook/ | grep -q 'staging-test-form'; then
        healthy=true
        break
    fi
    sleep 2
done
if test "$healthy" != true; then rollback; exit 1; fi
echo "Active staging release: $release"
echo "Previous staging release: $previous"

cd "$release"
codes_file=$(mktemp /root/umshova-staging-test-codes-XXXXXX)
if ! runuser -u dealuxe-staging -- env APP_ENV=staging "$base/venv/bin/python" -m tools.staging_provision_multiplayer_test > "$codes_file" 2>&1; then
    echo "Provisioning failed; diagnostic output stored in $codes_file"
    exit 1
fi
echo "Private test credentials stored in $codes_file"
grep -E '^(Tournament:|Staging-[0-9a-f]{8}-[1-4]:)' "$codes_file"
