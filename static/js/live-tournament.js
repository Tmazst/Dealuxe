/* Ke-Dezemba public event board and administrator presentation controls. */
(() => {
    'use strict';
    const root = document.getElementById('live-tournament-app');
    const $ = id => document.getElementById(id);
    const admin = root.dataset.admin === 'true';
    const preview = root.dataset.preview === 'true';
    const requestedStep = Number(new URLSearchParams(location.search).get('stage'));
    let previewStep = preview && Number.isInteger(requestedStep) && requestedStep >= 0 && requestedStep <= 6
        ? requestedStep : 0;
    let tournamentId = Number(root.dataset.tournamentId) || null;
    let overview = null;
    let control = null;
    let activeMatchId = null;
    let holdResultUntil = 0;
    let refreshing = false;
    let selectedStageIndex = null;
    let lastAnimatedResultId = null;
    let lastRenderedFocusIndex = null;
    const socket = !preview && typeof io === 'function' ? io({transports:['websocket','polling']}) : null;

    const stageOrder = {'Round of 16':0,'Quarter-Final':1,'Semi-Final':2,'Third-Place':3,'Final':4};
    const stageTitle = {'Round of 16':'Last 16','Quarter-Final':'Quarterfinals',
        'Semi-Final':'Semifinals','Third-Place':'Playoff','Final':'Final'};
    const nameOf = round => stageTitle[round] || round;
    const stageIndex = round => stageOrder[round] ?? 10;
    const matchOf = bracket => (overview?.matches || []).find(match => match.id === bracket.match_id);
    const titleOf = match => `${match.player1_name || 'TBD'} vs ${match.player2_name || 'TBD'}`;

    const previewStages = ['Registration', 'Last 16', 'Quarterfinals', 'Semifinals',
        'Third-place playoff', 'Final', 'Champion'];
    const previewNames = Array.from({length:16}, (_, index) => `Player ${String(index + 1).padStart(2, '0')}`);
    const previewRounds = [
        ['Round of 16', 1, [[1,2],[3,4],[5,6],[7,8],[9,10],[11,12],[13,14],[15,16]], [1,3,5,7,9,11,13,15]],
        ['Quarter-Final', 2, [[1,3],[5,7],[9,11],[13,15]], [1,5,9,13]],
        ['Semi-Final', 3, [[1,5],[9,13]], [1,9]],
        ['Third-Place', 4, [[5,13]], [5]],
        ['Final', 5, [[1,9]], [1]],
    ];
    function previewOverview(step) {
        let nextId = 100;
        const matches = [];
        const rounds = previewRounds.map(([roundName, stage, pairs, winners]) => ({
            round_name:roundName,
            matches:pairs.map(([first, second], index) => {
                const known = step >= stage;
                const status = step > stage ? 'completed' : step === stage ? 'scheduled' : 'pending';
                const id = nextId++;
                const bracket = {id, match_id:id, round_name:roundName, match_number:index + 1,
                    status, player1_id:known ? first : null, player2_id:known ? second : null,
                    player1_name:known ? previewNames[first - 1] : null,
                    player2_name:known ? previewNames[second - 1] : null,
                    winner_id:status === 'completed' ? winners[index] : null};
                const winnerId = status === 'completed' ? winners[index] : null;
                matches.push({id, status, player1_name:bracket.player1_name,
                    player2_name:bracket.player2_name, winner_id:winnerId,
                    winner_name:winnerId ? previewNames[winnerId - 1] : null,
                    win_type:status === 'completed' ? 'standard' : null,
                    completed_at:status === 'completed' ? new Date(1700000000000 + id * 1000).toISOString() : null,
                    watch_url:null});
                return bracket;
            }),
        }));
        return {
            tournament:{tournament_name:'Ke-Dezemba',
                status:step === 0 ? 'open' : step === 6 ? 'completed' : 'in_progress',
                schedule_message:'Saturday 12 December at 19:30 SAST. The admin controls the actual start.'},
            participants:previewNames.map((username, index) => ({user_id:index + 1, username, status:'registered'})),
            rounds, matches,
            podium:step === 6 ? [{placement:1, username:previewNames[0]},
                {placement:2, username:previewNames[8]}, {placement:3, username:previewNames[4]}] : null,
            stats:{completed_matches:matches.filter(match => match.status === 'completed').length,
                total_matches:matches.length, participant_count:previewNames.length},
        };
    }

    function showStatus(message) {
        if ($('admin-status')) $('admin-status').textContent = message;
    }
    async function json(url, options) {
        const response = await fetch(url, {credentials:'same-origin', cache:'no-store', ...options});
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.error || 'The live tournament is temporarily unavailable');
        return data;
    }
    function el(tag, className, value) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (value != null) node.textContent = value;
        return node;
    }
    function playerName(name, credit, showPoints = false) {
        const identity = el('span', 'player-credit-identity');
        identity.append(el('span', 'player-display-name', name));
        const badge = window.PlayerCredit?.medal(credit, showPoints);
        if (badge) identity.append(badge);
        return identity;
    }
    function matchTitle(target, match) {
        target.replaceChildren(
            playerName(match.player1_name || 'TBD', match.player1_credit),
            document.createTextNode(' vs '),
            playerName(match.player2_name || 'TBD', match.player2_credit),
        );
    }
    function roster() {
        const players = (overview?.participants || []).filter(player =>
            !['withdrawn','pending'].includes(player.status));
        const capacity = overview.tournament.max_players || 16;
        $('roster-count').textContent = `${players.length} / ${capacity}`;
        $('roster-title').textContent = capacity === 8 ? 'Starting eight' : 'Starting sixteen';
        $('show-capacity').textContent = capacity + ' PLAYERS \u00b7 ONE CHAMPION';
        $('roster-grid').replaceChildren(...players.map((player, index) => {
            const row = el('div', 'roster-player');
            const identity = el('div', 'roster-identity');
            identity.append(el('strong', '', player.username || 'Player'));
            const badge = window.PlayerCredit?.medal(player, true);
            if (badge) identity.append(badge);
            row.append(el('span', 'roster-number', String(index + 1).padStart(2, '0')), identity);
            return row;
        }));
    }
    function sortedRounds() {
        return [...(overview?.rounds || [])].sort((a,b) =>
            stageIndex(a.round_name) - stageIndex(b.round_name));
    }
    function allBrackets() {
        return sortedRounds().flatMap(round => round.matches || []);
    }
    function bracketOf(matchId) {
        return allBrackets().find(bracket => bracket.match_id === matchId) || null;
    }
    function activeShowMatch() {
        return (overview?.matches || []).find(match =>
            ['in_progress','paused'].includes(match.status) &&
            (!control?.sequential_enabled || control.released_match_id === match.id)) || null;
    }
    function latestCompletedMatch() {
        return [...(overview?.matches || [])].filter(match => match.status === 'completed')
            .sort((first, second) => {
                const firstTime = Date.parse(first.completed_at || '') || Number(first.id) || 0;
                const secondTime = Date.parse(second.completed_at || '') || Number(second.id) || 0;
                return secondTime - firstTime;
            })[0] || null;
    }
    function fixtureMeta(match) {
        const bracket = match ? bracketOf(match.id) : null;
        return bracket ? `${nameOf(bracket.round_name)} · Match ${bracket.match_number}` : 'Tournament fixture';
    }
    function readable(value) {
        if (!value) return '';
        return String(value).replaceAll('_', ' ').replace(/\b\w/g, letter => letter.toUpperCase());
    }
    function activeStage() {
        if (!overview || overview.tournament.status === 'open') return -1;
        if (overview.tournament.status === 'completed') return 5;
        const round = sortedRounds().find(row => row.matches.some(bracket =>
            bracket.status !== 'completed'));
        return round ? stageIndex(round.round_name) : 5;
    }
    function focusedStage() {
        if (control?.scene === 'playoffs') return stageOrder['Third-Place'];
        if (overview.tournament.max_players === 8 && selectedStageIndex === 0) selectedStageIndex = null;
        if (selectedStageIndex != null) return selectedStageIndex;
        return Math.max(0, Math.min(activeStage(), 4));
    }
    function stageTrack() {
        const current = activeStage();
        const selected = focusedStage();
        const labels = ['Last 16','Quarterfinals','Semifinals','Playoff','Final'];
        $('stage-track').replaceChildren(...labels.map((label, index) => {
            const step = el('button', 'stage-step', label);
            step.type = 'button';
            step.setAttribute('aria-pressed', String(index === selected));
            step.title = `View ${label}`;
            if (index === current) {
                step.classList.add('current');
                step.setAttribute('aria-current', 'step');
            }
            if (index < current) step.classList.add('done');
            if (index === selected) step.classList.add('selected');
            step.addEventListener('click', () => {
                selectedStageIndex = index;
                stageTrack();
                rounds();
            });
            return step;
        }).slice(overview.tournament.max_players === 8 ? 1 : 0));
        $('show-stage-label').textContent = current < 0 ? 'Registration' : current > 4
            ? 'Champion crowned' : labels[current];
    }
    function showFlow() {
        const active = activeShowMatch();
        const released = (overview?.matches || []).find(match =>
            match.id === control?.released_match_id &&
            ['scheduled','in_progress','paused'].includes(match.status)) || null;
        const focus = active || released;
        const focusCard = $('focus-card');
        focusCard.classList.remove('live', 'called', 'complete', 'standby');
        $('focus-watch').hidden = true;

        if (active) {
            focusCard.classList.add('live');
            $('focus-kicker').textContent = 'LIVE NOW';
            $('focus-state').textContent = active.status === 'paused' ? 'PAUSED' : 'ON AIR';
            matchTitle($('focus-title'), active);
            $('focus-meta').textContent = fixtureMeta(active);
            $('focus-note').textContent = active.status === 'paused'
                ? 'The Arena remains open while the players reconnect.'
                : 'The live Arena has taken over this screen automatically.';
            $('focus-watch').href = `/arena?view=broadcast&tournament_id=${tournamentId}`;
            $('focus-watch').hidden = false;
        } else if (released) {
            focusCard.classList.add('called');
            $('focus-kicker').textContent = 'UP NEXT';
            $('focus-state').textContent = 'CALLED TO PLAY';
            matchTitle($('focus-title'), released);
            $('focus-meta').textContent = fixtureMeta(released);
            $('focus-note').textContent = 'The Arena will open automatically as soon as this match starts.';
        } else if (overview.tournament.status === 'completed') {
            const champion = (overview.podium || []).find(row => row.placement === 1);
            focusCard.classList.add('complete');
            $('focus-kicker').textContent = 'EVENT COMPLETE';
            $('focus-state').textContent = 'CHAMPION CROWNED';
            $('focus-title').replaceChildren(playerName(champion?.username || overview.tournament.winner_name || 'Tournament complete', champion?.credit));
            $('focus-meta').textContent = 'The road to the final is complete.';
            $('focus-note').textContent = 'Review the final results and every completed fixture below.';
        } else {
            focusCard.classList.add('standby');
            $('focus-kicker').textContent = overview.tournament.status === 'open'
                ? 'REGISTRATION OPEN' : 'TOURNAMENT DESK';
            $('focus-state').textContent = 'STANDBY';
            $('focus-title').textContent = overview.tournament.status === 'open'
                ? 'Waiting for the bracket' : 'Waiting for the next fixture';
            $('focus-meta').textContent = overview.tournament.status === 'open'
                ? `${overview?.stats?.participant_count || 0} of ${overview.tournament.max_players || 16} players registered`
                : 'The host has not called the next match yet.';
            $('focus-note').textContent = 'This panel updates when the host releases a fixture.';
        }

        const latest = latestCompletedMatch();
        document.querySelector('.result-card')?.classList.toggle(
            'fresh', Boolean(latest && latest.id !== lastAnimatedResultId),
        );
        if (latest) {
            const resultBracket = bracketOf(latest.id);
            $('latest-result-title').replaceChildren(playerName(latest.winner_name || 'Winner', latest.winner_credit), document.createTextNode(' advances'));
            const resultParts = [fixtureMeta(latest)];
            if (latest.win_type) resultParts.push(`${readable(latest.win_type)} win`);
            if (resultBracket?.player1_name && resultBracket?.player2_name) {
                resultParts.push(`${resultBracket.player1_name} vs ${resultBracket.player2_name}`);
            }
            $('latest-result-meta').textContent = resultParts.join(' · ');
        } else {
            $('latest-result-title').textContent = 'No results yet';
            $('latest-result-meta').textContent = focus
                ? `${fixtureMeta(focus)} will produce the first result.`
                : 'Completed matches will appear here.';
        }

        const completed = Number(overview?.stats?.completed_matches || 0);
        const total = Math.max(
            Number(overview?.stats?.total_matches || overview?.matches?.length || 0),
            Number(overview.tournament.max_players || 0),
        );
        const remaining = Math.max(total - completed, 0);
        const percent = total ? Math.min((completed / total) * 100, 100) : 0;
        $('progress-count').textContent = `${completed} / ${total}`;
        $('progress-bar').style.width = `${percent}%`;
        $('progress-stage').textContent = $('show-stage-label').textContent;
        $('progress-remaining').textContent = remaining
            ? `${remaining} match${remaining === 1 ? '' : 'es'} remaining`
            : total ? 'All matches completed' : 'Waiting for the bracket';
        const progress = $('tournament-progress');
        progress.setAttribute('aria-valuemax', String(total));
        progress.setAttribute('aria-valuenow', String(completed));
    }
    function fixture(bracket, animatedResultId=null) {
        const match = matchOf(bracket);
        const status = match?.status || bracket.status || 'pending';
        const card = el('article', 'fixture');
        if (status === 'in_progress' || status === 'paused') card.classList.add('live');
        if (control?.released_match_id === bracket.match_id) card.classList.add('released');
        if (match?.id === animatedResultId) card.classList.add('latest');
        const head = el('div', 'fixture-head');
        head.append(el('span', '', `Match ${bracket.match_number}`),
            el('span', '', status === 'in_progress' ? 'LIVE' : status.replaceAll('_',' ')));
        card.append(head);
        for (const seat of [1,2]) {
            const id = bracket[`player${seat}_id`];
            const player = el('div', 'fixture-player');
            if (bracket.winner_id === id && id) player.classList.add('winner');
            if (bracket.status === 'completed' && bracket.winner_id !== id && id) player.classList.add('loser');
            player.append(playerName(bracket[`player${seat}_name`] || 'To be decided', bracket[`player${seat}_credit`]),
                el('span', '', bracket.winner_id === id && id ? 'WINNER' : ''));
            card.append(player);
        }
        const foot = el('div', 'fixture-footer');
        foot.append(el('span', '', control?.released_match_id === bracket.match_id && status === 'scheduled'
            ? 'Called to play' : bracket.status === 'completed' ? 'Result confirmed' : ''));
        if (match?.watch_url) {
            const link = el('a', '', status === 'in_progress' ? 'Watch game' : 'Replay result');
            link.href = match.watch_url;
            foot.append(link);
        }
        card.append(foot);
        return card;
    }
    function rounds() {
        const scene = control?.scene || 'auto';
        let rows = sortedRounds();
        if (scene === 'playoffs') rows = rows.filter(row => row.round_name === 'Third-Place');
        const focusIndex = scene === 'playoffs' ? stageOrder['Third-Place'] : focusedStage();
        const focusChanged = focusIndex !== lastRenderedFocusIndex;
        rows.sort((first, second) => {
            const firstFocused = stageIndex(first.round_name) === focusIndex;
            const secondFocused = stageIndex(second.round_name) === focusIndex;
            if (firstFocused !== secondFocused) return firstFocused ? -1 : 1;
            return stageIndex(first.round_name) - stageIndex(second.round_name);
        });
        const latest = latestCompletedMatch();
        const animatedResultId = latest && latest.id !== lastAnimatedResultId ? latest.id : null;
        const grid = $('rounds-grid');
        grid.replaceChildren(...rows.map(round => {
            const index = stageIndex(round.round_name);
            const focused = index === focusIndex;
            const completedCount = round.matches.filter(row => row.status === 'completed').length;
            const section = el('section', 'round-card');
            section.classList.add(focused ? 'focused' : 'compact');
            if (focused && focusChanged) section.classList.add('entering');
            if (index === activeStage()) section.classList.add('current');
            if (!focused) section.classList.add(index < activeStage() ? 'past' : 'future');

            const heading = el('div', 'round-card-heading');
            const headingCopy = el('div', '');
            headingCopy.append(el('h3', '', nameOf(round.round_name)),
                el('small', '', `${round.matches.length} fixture${round.matches.length === 1 ? '' : 's'}`));
            heading.append(headingCopy);
            if (focused) {
                const stageStatus = index === activeStage() ? 'CURRENT STAGE'
                    : index < activeStage() ? 'EARLIER RESULTS' : 'STAGE PREVIEW';
                heading.append(el('span', 'round-focus-label', stageStatus));
            }
            section.append(heading);

            const matches = scene === 'results' ? round.matches.filter(row => row.status === 'completed')
                : round.matches;
            if (focused) {
                const fixtures = el('div', 'round-fixtures');
                if (matches.length) fixtures.append(...matches.map(bracket =>
                    fixture(bracket, animatedResultId)));
                else fixtures.append(el('p', 'round-empty', 'Awaiting results'));
                section.append(fixtures);
            } else {
                const summary = completedCount === round.matches.length
                    ? `${completedCount} result${completedCount === 1 ? '' : 's'} confirmed`
                    : completedCount ? `${completedCount} of ${round.matches.length} completed`
                    : index > activeStage() ? 'Awaiting qualifiers' : 'No results yet';
                section.append(el('p', 'round-summary', summary));
                const open = el('button', 'round-open', index < activeStage()
                    ? 'View results' : 'Preview fixtures');
                open.type = 'button';
                open.addEventListener('click', () => {
                    selectedStageIndex = index;
                    stageTrack();
                    rounds();
                });
                section.append(open);
            }
            return section;
        }));
        lastRenderedFocusIndex = focusIndex;
        if (latest) lastAnimatedResultId = latest.id;
        const completed = overview?.stats?.completed_matches || 0;
        const total = Math.max(overview?.stats?.total_matches || overview?.matches?.length || 0,
            overview?.tournament?.max_players || 0);
        $('fixture-summary').textContent = `${completed} of ${total} completed`;
    }
    function presentation() {
        if (!overview) {
            $('show-status-label').textContent = 'AWAITING THE EVENT';
            $('admin-create') && ($('admin-create').hidden = !admin);
            return;
        }
        const tournament = overview.tournament;
        const title = tournament.tournament_name || 'Ke-Dezemba';
        $('show-name').textContent = title.toUpperCase();
        $('show-heading').textContent = title;
        document.title = `${title} · uMshova Live Tournament`;
        $('show-status-label').textContent = tournament.status === 'completed' ? 'EVENT COMPLETE'
            : tournament.status === 'open' ? 'REGISTRATION OPEN' : 'TOURNAMENT IN PROGRESS';
        $('show-intro').textContent = tournament.schedule_message || 'The road from sixteen players to the final table.';
        const active = activeShowMatch();
        const released = (overview?.matches || []).find(match =>
            match.id === control?.released_match_id && match.status === 'scheduled');
        $('show-next-label').textContent = active
            ? `${fixtureMeta(active)} is live now.`
            : released ? `${fixtureMeta(released)} has been called to play.`
            : tournament.status === 'open' ? 'Players can register before showtime.'
            : 'Waiting for the admin to call the next fixture.';
        if (preview) $('show-next-label').textContent = 'Sample results for layout review.';
        roster(); stageTrack(); showFlow(); rounds();
        const scene = control?.scene || 'auto';
        $('roster-panel').hidden = scene !== 'roster' && tournament.status !== 'open';
        $('fixtures-panel').hidden = scene === 'roster' || scene === 'champion' || (preview && previewStep === 0);
        const podium = overview.podium || [];
        const champion = podium.find(row => row.placement === 1);
        const runner = podium.find(row => row.placement === 2);
        $('champion-panel').hidden = !(scene === 'champion' || tournament.status === 'completed') || !champion;
        $('champion-name').replaceChildren(playerName(champion?.username || tournament.winner_name || 'Champion', champion?.credit));
        $('runner-up-name').replaceChildren(...(runner?.username
            ? [document.createTextNode('Runner-up: '), playerName(runner.username, runner.credit)] : []));
        if (admin && !preview) adminControls();
    }
    function liveOverlay() {
        const active = activeShowMatch();
        if (active) {
            activeMatchId = active.id;
            holdResultUntil = 0;
            matchTitle($('featured-label'), active);
            $('featured-round-label').textContent = fixtureMeta(active);
            const frame = $('featured-arena');
            const url = `/arena?view=broadcast&tournament_id=${tournamentId}`;
            if (frame.getAttribute('src') !== url) frame.src = url;
            $('featured-arena-fallback').href = url;
            $('featured-arena-fallback').hidden = false;
            $('featured-game').hidden = false;
        } else if (activeMatchId && Date.now() < holdResultUntil) {
            $('featured-game').hidden = false;
        } else {
            if (activeMatchId && !holdResultUntil) {
                holdResultUntil = Date.now() + 12000;
                $('featured-game').hidden = false;
                return;
            }
            activeMatchId = null;
            holdResultUntil = 0;
            $('featured-game').hidden = true;
            $('featured-arena').removeAttribute('src');
            $('featured-arena-fallback').hidden = true;
        }
    }
    function adminControls() {
        $('admin-create').hidden = true;
        $('admin-operations').hidden = false;
        const select = $('admin-fixture');
        const selected = select.value;
        select.replaceChildren(new Option('Hold all fixtures', ''));
        const matches = (overview.matches || []).filter(match =>
            ['scheduled','in_progress','paused'].includes(match.status));
        matches.forEach(match => select.append(new Option(
            `${match.id} · ${titleOf(match)} (${match.status})`, String(match.id),
        )));
        select.value = matches.some(match => String(match.id) === selected) ? selected
            : control?.released_match_id ? String(control.released_match_id) : '';
        if (document.activeElement !== $('admin-scene')) $('admin-scene').value = control?.scene || 'auto';
        $('admin-start').hidden = overview.tournament.status !== 'open';
        const registered = (overview.participants || []).filter(row => row.status === 'registered');
        const reduce = overview.tournament.max_players === 16 && registered.length === 8
            && overview.tournament.cash_prizes_enabled && overview.tournament.entry_balance_type === 'real'
            && registered.every(row => row.payment_status === 'completed' && row.paid_amount === overview.tournament.entry_fee);
        $('admin-start').dataset.reduce = String(reduce);
        $('admin-start').textContent = reduce ? 'Start with 8 players' : 'Start tournament';
        $('admin-start').disabled = !reduce && registered.length !== overview.tournament.max_players;
        showStatus(control?.sequential_enabled ? 'One game at a time is enforced.' : 'Fixture gate is not enabled.');
    }
    async function refresh() {
        if (refreshing) return;
        refreshing = true;
        try {
            const publicState = await json('/api/live_tournament' + (tournamentId ? `?tournament_id=${tournamentId}` : ''));
            tournamentId = publicState.tournament_id;
            control = publicState.control;
            if (tournamentId) {
                overview = await json(`/api/tournaments/${tournamentId}/overview`);
                if (!root.dataset.tournamentId) history.replaceState(null, '', `/live_tournament?tournament_id=${tournamentId}`);
            }
            presentation(); liveOverlay();
        } catch (error) {
            $('show-next-label').textContent = error.message;
        } finally { refreshing = false; }
    }
    async function updateControl(payload) {
        try {
            const data = await json(`/api/admin/live-tournament/${tournamentId}`, {
                method:'PATCH', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload),
            });
            control = data.control;
            showStatus('Broadcast controls saved.');
            refresh();
        } catch (error) { showStatus(error.message); }
    }
    if (admin && !preview) {
        const sastNow = new Date(Date.now() + 2 * 60 * 60 * 1000);
        const nextSaturday = new Date(Date.UTC(
            sastNow.getUTCFullYear(), sastNow.getUTCMonth(), sastNow.getUTCDate()
                + (6 - sastNow.getUTCDay() + 7) % 7, 19, 30,
        ));
        if (nextSaturday <= sastNow) nextSaturday.setUTCDate(nextSaturday.getUTCDate() + 7);
        $('event-start').value = nextSaturday.toISOString().slice(0,16);
        $('admin-save-scene').addEventListener('click', () =>
            updateControl({scene:$('admin-scene').value}));
        $('admin-release').addEventListener('click', () =>
            updateControl({released_match_id:$('admin-fixture').value ? Number($('admin-fixture').value) : null}));
        $('admin-start').addEventListener('click', async () => {
            try {
                const reduce = $('admin-start').dataset.reduce === 'true';
                if (reduce && !window.confirm('Reduce this live tournament from 16 to 8 seats and start now? The eight paid entries will be retained. This cannot be undone.')) return;
                await json(`/api/tournaments/${tournamentId}/lock`, {
                    method:'POST', headers:{'Content-Type':'application/json'},
                    body:JSON.stringify(reduce ? {target_capacity:8} : {}),
                });
                showStatus('Tournament started. Call the first fixture.'); refresh();
            } catch (error) { showStatus(error.message); }
        });
        $('create-event').addEventListener('click', async () => {
            const name = $('event-name').value.trim();
            const eventStart = $('event-start').value;
            if (!name || !eventStart) { showStatus('Enter an event name and advertised start time.'); return; }
            try {
                const level = Number($('event-level').value);
                const created = await json('/api/tournaments/create', {
                    method:'POST', headers:{'Content-Type':'application/json'},
                    body:JSON.stringify({tournament_name:name,tournament_type:'deluxe',
                        is_promotional:true,show_event:true,event_start_local:eventStart,
                        card_count:8,game_level:level,turn_duration_seconds:level === 2 ? 60 : 300,
                        is_auto_lock:false}),
                });
                location.href = `/live_tournament?tournament_id=${created.tournament.id}`;
            } catch (error) { showStatus(error.message); }
        });
    }
    if (preview) {
        control = {scene:'auto', sequential_enabled:true, released_match_id:null};
        const renderPreview = () => {
            overview = previewOverview(previewStep);
            control.released_match_id = overview.matches.find(match =>
                match.status === 'scheduled' && match.player1_name && match.player2_name)?.id || null;
            history.replaceState(null, '', `/live_tournament?preview=1&stage=${previewStep}`);
            $('preview-stage').textContent = previewStages[previewStep];
            $('preview-previous').disabled = previewStep === 0;
            $('preview-next').disabled = previewStep === previewStages.length - 1;
            presentation();
        };
        $('preview-previous').addEventListener('click', () => {
            previewStep--;
            selectedStageIndex = null;
            renderPreview();
        });
        $('preview-next').addEventListener('click', () => {
            previewStep++;
            selectedStageIndex = null;
            renderPreview();
        });
        $('preview-scene').addEventListener('change', event => {
            control.scene = event.target.value;
            presentation();
        });
        $('preview-game').addEventListener('click', () => {
            const current = previewOverview(Math.max(1, Math.min(previewStep, 5))).rounds
                .find(round => stageIndex(round.round_name) === Math.max(0, Math.min(previewStep - 1, 4)));
            const game = current?.matches[0];
            $('preview-game-title').textContent = game ?
                `${game.player1_name || 'Player 01'} vs ${game.player2_name || 'Player 02'}` : 'Player 01 vs Player 02';
            $('featured-label').textContent = 'Featured match preview';
            $('featured-round-label').textContent = game
                ? `${nameOf(game.round_name)} · Match ${game.match_number}` : 'Sample Arena';
            $('featured-arena-fallback').hidden = true;
            $('featured-arena').hidden = true;
            $('preview-arena').hidden = false;
            $('featured-game').hidden = false;
        });
        $('preview-close-game').addEventListener('click', () => {
            $('featured-game').hidden = true;
        });
        renderPreview();
    }
    if (socket) {
        socket.on('connect', () => socket.emit('watch_live'));
        socket.on('tournament_updated', refresh);
        socket.on('live_refresh', refresh);
        socket.on('match_complete', refresh);
    }
    if (!preview) {
        refresh();
        setInterval(refresh, 4000);
    }
})();
