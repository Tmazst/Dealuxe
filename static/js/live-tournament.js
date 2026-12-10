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
                matches.push({id, status, player1_name:bracket.player1_name,
                    player2_name:bracket.player2_name, watch_url:null});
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
            stats:{completed_matches:matches.filter(match => match.status === 'completed').length},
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
    function roster() {
        const players = (overview?.participants || []).filter(player =>
            !['withdrawn','pending'].includes(player.status));
        $('roster-count').textContent = `${players.length} / 16`;
        $('roster-grid').replaceChildren(...players.map((player, index) => {
            const row = el('div', 'roster-player');
            row.append(el('span', 'roster-number', String(index + 1).padStart(2, '0')),
                el('strong', '', player.username || 'Player'));
            return row;
        }));
    }
    function sortedRounds() {
        return [...(overview?.rounds || [])].sort((a,b) =>
            stageIndex(a.round_name) - stageIndex(b.round_name));
    }
    function activeStage() {
        if (!overview || overview.tournament.status === 'open') return -1;
        if (overview.tournament.status === 'completed') return 5;
        const round = sortedRounds().find(row => row.matches.some(bracket =>
            bracket.status !== 'completed'));
        return round ? stageIndex(round.round_name) : 5;
    }
    function stageTrack() {
        const current = activeStage();
        const labels = ['Last 16','Quarterfinals','Semifinals','Playoff','Final'];
        $('stage-track').replaceChildren(...labels.map((label, index) => {
            const step = el('div', 'stage-step', label);
            if (index === current) step.classList.add('current');
            if (index < current) step.classList.add('done');
            return step;
        }));
        $('show-stage-label').textContent = current < 0 ? 'Registration' : current > 4
            ? 'Champion crowned' : labels[current];
    }
    function fixture(bracket) {
        const match = matchOf(bracket);
        const status = match?.status || bracket.status || 'pending';
        const card = el('article', 'fixture');
        if (status === 'in_progress' || status === 'paused') card.classList.add('live');
        if (control?.released_match_id === bracket.match_id) card.classList.add('released');
        const head = el('div', 'fixture-head');
        head.append(el('span', '', `Match ${bracket.match_number}`),
            el('span', '', status === 'in_progress' ? 'LIVE' : status.replaceAll('_',' ')));
        card.append(head);
        for (const seat of [1,2]) {
            const id = bracket[`player${seat}_id`];
            const player = el('div', 'fixture-player');
            if (bracket.winner_id === id && id) player.classList.add('winner');
            if (bracket.status === 'completed' && bracket.winner_id !== id && id) player.classList.add('loser');
            player.append(el('span', '', bracket[`player${seat}_name`] || 'To be decided'),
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
        const grid = $('rounds-grid');
        grid.replaceChildren(...rows.map(round => {
            const section = el('section', 'round-card');
            if (stageIndex(round.round_name) === activeStage()) section.classList.add('current');
            section.append(el('h3', '', nameOf(round.round_name)),
                el('small', '', `${round.matches.length} fixture${round.matches.length === 1 ? '' : 's'}`));
            const matches = scene === 'results' ? round.matches.filter(row => row.status === 'completed')
                : round.matches;
            if (matches.length) section.append(...matches.map(fixture));
            else section.append(el('p', '', 'Awaiting results'));
            return section;
        }));
        $('fixture-summary').textContent = `${overview?.stats?.completed_matches || 0} completed`;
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
        $('show-next-label').textContent = control?.released_match_id
            ? `Fixture #${control.released_match_id} has been called.`
            : tournament.status === 'open' ? 'Players can register before showtime.'
            : 'Waiting for the admin to call the next fixture.';
        if (preview) $('show-next-label').textContent = 'Sample results for layout review.';
        roster(); stageTrack(); rounds();
        const scene = control?.scene || 'auto';
        $('roster-panel').hidden = scene !== 'roster' && tournament.status !== 'open';
        $('fixtures-panel').hidden = scene === 'roster' || scene === 'champion' || (preview && previewStep === 0);
        const podium = overview.podium || [];
        const champion = podium.find(row => row.placement === 1);
        const runner = podium.find(row => row.placement === 2);
        $('champion-panel').hidden = !(scene === 'champion' || tournament.status === 'completed') || !champion;
        $('champion-name').textContent = champion?.username || tournament.winner_name || 'Champion';
        $('runner-up-name').textContent = runner?.username ? `Runner-up: ${runner.username}` : '';
        if (admin && !preview) adminControls();
    }
    function liveOverlay() {
        const active = (overview?.matches || []).find(match =>
            ['in_progress','paused'].includes(match.status) &&
            (!control?.sequential_enabled || control.released_match_id === match.id));
        if (active) {
            activeMatchId = active.id;
            holdResultUntil = 0;
            $('featured-label').textContent = titleOf(active);
            const frame = $('featured-arena');
            const url = `/arena?view=broadcast&tournament_id=${tournamentId}`;
            if (frame.getAttribute('src') !== url) frame.src = url;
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
        $('admin-start').disabled = (overview.participants || []).filter(row => row.status === 'registered').length !== 16;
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
                await json(`/api/tournaments/${tournamentId}/lock`, {method:'POST'});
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
            history.replaceState(null, '', `/live_tournament?preview=1&stage=${previewStep}`);
            $('preview-stage').textContent = previewStages[previewStep];
            $('preview-previous').disabled = previewStep === 0;
            $('preview-next').disabled = previewStep === previewStages.length - 1;
            presentation();
        };
        $('preview-previous').addEventListener('click', () => { previewStep--; renderPreview(); });
        $('preview-next').addEventListener('click', () => { previewStep++; renderPreview(); });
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
