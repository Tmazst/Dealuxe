(function () {
    'use strict';
    const root = document.getElementById('live-broadcast');
    const transports = JSON.parse(root.dataset.transports || '["polling","websocket"]');
    const state = {
        payload: null, selections: [[], []], tableKey: null, sceneAfter: 0,
    };
    const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
    const socket = window.io ? io({transports, reconnection:true, reconnectionAttempts:Infinity}) : null;
    const $ = id => document.getElementById(id);
    const playerControls = window.createLiveArenaPlayer?.({root, socket, refresh, applySelections});
    const text = (id, value) => { const el=$(id); if(el) el.textContent=value == null ? '' : value; };
    const initials = name => String(name || 'P').split(/\s+/).slice(0,2).map(p=>p[0]).join('').toUpperCase();
    function cardElement(card) {
        const el = document.createElement('div');
        el.className = 'broadcast-card';
        const face = /^(10|[2-9AJQK])([♥♦♣♠])$/.exec(card || '');
        if (!face) {
            el.classList.add('hidden');
            el.setAttribute('aria-label', 'Face-down card');
            return el;
        }
        const [, rank, suit] = face;
        el.setAttribute('role', 'img');
        el.setAttribute('aria-label', rank + suit);
        el.classList.toggle('red', '♥♦'.includes(suit));
        if ('JQK'.includes(rank)) el.classList.add('face-' + rank.toLowerCase());
        for (const [className, value] of [
            ['card-corner corner-top', rank + suit],
            ['card-pip', suit],
            ['card-corner corner-bottom', rank + suit],
        ]) {
            const label = document.createElement('span');
            label.className = className;
            label.textContent = value;
            label.setAttribute('aria-hidden', 'true');
            el.append(label);
        }
        return el;
    }

    function renderResultHand(container, cards) {
        const key = JSON.stringify(cards ?? null);
        if (container.dataset.cards === key) return;
        container.dataset.cards = key;
        container.hidden = !Array.isArray(cards);
        container.replaceChildren();
        if (container.hidden) return;
        if (cards.length) {
            container.append(...cards.map(cardElement));
        } else {
            container.textContent = 'No cards remaining';
        }
    }

    function renderHand(seat, player, payload) {
        const hand = $('hand-' + seat);
        const view = playerControls?.view;
        const mine = view?.seat === seat;
        const broadcastVisible = !view && payload.hands_visible && Array.isArray(payload.hands?.[seat]);
        const cards = mine ? view.hand
            : broadcastVisible ? payload.hands[seat]
            : Array(Math.min(player.hand_count || 0, 52)).fill(null);
        hand.setAttribute('aria-label', mine ? 'Your hand' : seat === 0 ? 'Player A hand' : 'Player B hand');
        const key = JSON.stringify(cards);
        if (hand.dataset.cards !== key) {
            hand.dataset.cards = key;
            hand.replaceChildren(...cards.map((card, index) => {
                const el = cardElement(card);
                const offset = index - (cards.length - 1) / 2;
                el.style.setProperty('--hand-offset', offset * Math.min(13, 75 / cards.length) + '%');
                el.style.setProperty('--card-rotation', offset * Math.min(5, 28 / cards.length) + 'deg');
                return el;
            }));
        }
        applySelections(seat);
    }

    function applySelections(seat) {
        const mine = playerControls?.view?.seat === seat;
        const positions = mine ? playerControls.selection : state.selections[seat];
        const focusedCard = mine ? playerControls.focusedCard : null;
        Array.from($('hand-' + seat).children).forEach((card, position) => {
            card.classList.toggle('selected', positions.includes(position));
            card.classList.toggle('live-cursor', position === focusedCard);
        });
    }

    function renderPlayed(payload) {
        const exchange = payload.exchange;
        const attack = exchange?.attack_card;
        const stacked = exchange?.defense_cards || exchange?.trail_cards || payload.last_play || [];
        const cards = stacked.slice(-3);
        const key = JSON.stringify([payload.match_id, exchange?.id, attack, cards]);
        const area = $('played-cards');
        if (key !== state.tableKey) {
            state.tableKey = key;
            area.replaceChildren();
            if (attack) {
                const attackCard = cardElement(attack);
                attackCard.classList.add('played-attack');
                area.append(attackCard);
            }
            if (cards.length) {
                const pile = document.createElement('div');
                pile.className = 'played-stack';
                cards.forEach((card, index) => {
                    const el = cardElement(card);
                    el.dataset.rotation = index === cards.length - 1 ? 12 : index === 0 ? -9 : 0;
                    el.style.setProperty('--stack-rotation', el.dataset.rotation + 'deg');
                    pile.append(el);
                });
                area.append(pile);
            }
        }
        return area;
    }

    function flyCard(source, target, card, delay = 0) {
        if (!source?.width || !target || typeof target.animate !== 'function') return;
        const end = target.getBoundingClientRect();
        if (!end.width) return;
        const ghost = card ? target.cloneNode(true) : cardElement();
        ghost.classList.add('card-flight');
        ghost.setAttribute('aria-hidden', 'true');
        const width = target.offsetWidth;
        const height = target.offsetHeight;
        ghost.style.left = source.left + source.width / 2 - width / 2 + 'px';
        ghost.style.top = source.top + source.height / 2 - height / 2 + 'px';
        ghost.style.width = width + 'px';
        ghost.style.height = height + 'px';
        document.body.append(ghost);
        const x = end.left + end.width / 2 - source.left - source.width / 2;
        const y = end.top + end.height / 2 - source.top - source.height / 2;
        const scale = source.width / width;
        const rotation = card && target.parentElement.classList.contains('played-stack')
            ? Number(target.dataset.rotation || 0) : 0;
        target.classList.add('in-flight');
        const animation = ghost.animate([
            {transform: 'scale(' + scale + ') rotate(' + (y > 0 ? -8 : 8) + 'deg)'},
            {transform: 'translate(' + x + 'px,' + y + 'px) rotate(' + rotation + 'deg)'},
        ], {duration: 500, delay, easing: 'cubic-bezier(.22,.85,.25,1)', fill: 'both'});
        const cleanup = () => {
            target.classList.remove('in-flight');
            ghost.remove();
        };
        animation.finished.then(cleanup, cleanup);
    }

    // [waveform, start frequency, end frequency, offset, duration, gain]
    const audioCues = {
        pick: [['triangle', 1100, 680, 0, 0.055, 0.055]],
        attack: [
            ['square', 220, 118, 0, 0.22, 0.075],
            ['triangle', 1200, 460, 0, 0.095, 0.055],
        ],
        defend: [
            ['triangle', 540, 420, 0, 0.15, 0.06],
            ['triangle', 810, 710, 0.095, 0.18, 0.05],
        ],
        draw: [['triangle', 360, 720, 0, 0.18, 0.065]],
        start: [
            ['sine', 620, 620, 0, 0.25, 0.09],
            ['triangle', 930, 930, 0.105, 0.36, 0.07],
        ],
        end: [
            ['sine', 523, 523, 0, 0.35, 0.11],
            ['sine', 659, 659, 0.18, 0.35, 0.10],
            ['sine', 784, 784, 0.36, 0.48, 0.10],
        ],
    };
    const audioButton = $('live-audio-unlock');
    const Audio = window.AudioContext || window.webkitAudioContext;
    let audioContext;

    function syncAudioButton() {
        audioButton.hidden = !state.payload?.settings.sound_enabled
            || !audioContext || audioContext.state === 'running';
    }

    function prepareAudio() {
        if (!audioContext && Audio && state.payload?.settings.sound_enabled) {
            try {
                audioContext = new Audio();
                audioContext.addEventListener('statechange', syncAudioButton);
            } catch (_) {
                // The visual broadcast can continue if audio is unavailable.
            }
        }
        syncAudioButton();
    }

    function playSound(cue) {
        if (!state.payload?.settings.sound_enabled || audioContext?.state !== 'running') return;
        const now = audioContext.currentTime;
        for (const [waveform, from, to, offset, duration, volume] of audioCues[cue]) {
            const start = now + offset;
            const stop = start + duration;
            const oscillator = audioContext.createOscillator();
            const envelope = audioContext.createGain();
            oscillator.type = waveform;
            oscillator.frequency.setValueAtTime(from, start);
            oscillator.frequency.exponentialRampToValueAtTime(to, stop);
            envelope.gain.setValueAtTime(0.001, start);
            envelope.gain.exponentialRampToValueAtTime(volume, start + 0.008);
            envelope.gain.exponentialRampToValueAtTime(0.001, stop);
            oscillator.connect(envelope);
            envelope.connect(audioContext.destination);
            oscillator.addEventListener('ended', () => {
                oscillator.disconnect();
                envelope.disconnect();
            }, {once:true});
            oscillator.start(start);
            oscillator.stop(stop);
        }
    }

    audioButton.addEventListener('click', async () => {
        try {
            await audioContext?.resume();
            syncAudioButton();
            playSound('pick');
        } catch (_) {
            syncAudioButton();
        }
    });

    function drewCard(move, previous, payload) {
        const before = previous.players[move.seat].hand_count;
        const after = payload.players[move.seat].hand_count;
        return before != null && after > before;
    }

    function playMoveSound(move, previous, payload) {
        if (move.action === 'attack' || move.action === 'rule8_drop') playSound('attack');
        if (move.action === 'defend') playSound('defend');
        if (move.action === 'draw' && drewCard(move, previous, payload)) playSound('draw');
    }

    let visibleScene = 'standby';
    function isResultScene(name) {
        return name === 'winner' || name === 'championship';
    }

    function showScene(name, sameMatch) {
        if (sameMatch && isResultScene(name) && !isResultScene(visibleScene)) playSound('end');
        visibleScene = name;
        document.querySelectorAll('.scene').forEach(el=>el.classList.toggle('active',el.id===`scene-${name}`));
    }

    function moveSources(move) {
        const hand = $('hand-' + move.seat);
        const selected = Array.from(hand.querySelectorAll('.selected'));
        const cards = selected.length ? selected : Array.from(hand.children).slice(-3);
        return cards.map(card => card.getBoundingClientRect());
    }

    function animateMove(move, sources, area, previous, payload) {
        if (move.action === 'draw') {
            if (drewCard(move, previous, payload)) {
                const pile = $('draw-stack').querySelector('.card-back');
                flyCard(pile.getBoundingClientRect(), $('hand-' + move.seat).lastElementChild, false);
            }
            return;
        }
        let targets = [];
        if (move.action === 'attack') targets = area.querySelectorAll('.played-attack');
        if (move.action === 'defend') targets = area.querySelectorAll('.played-stack .broadcast-card');
        if (move.action === 'rule8_drop') {
            targets = Array.from(area.querySelectorAll('.played-stack .broadcast-card')).slice(-1);
        }
        targets.forEach((target, index) => {
            flyCard(sources[index] || sources.at(-1), target, true, index * 100);
        });
        setTimeout(() => {
            if (state.payload?.table_move?.id !== move.id) return;
            const effect = $('effect-burst');
            effect.className = 'effect-burst';
            effect.classList.toggle('trail', move.action.startsWith('rule8'));
            effect.classList.toggle('defense', move.action === 'defend');
            void effect.offsetWidth;
            effect.classList.add('active');
        }, targets.length ? 500 : 0);
    }

    function renderUpcoming(tournament) {
        text('upcoming-name', tournament.name);
        text('upcoming-host', tournament.host);
        text('upcoming-joined', tournament.joined);
        text('upcoming-left', tournament.seats_left);
        const progress = $('upcoming-progress');
        progress.max = tournament.capacity;
        progress.value = tournament.joined;
        if (tournament.started) {
            text('upcoming-status', 'Waiting for players to start the match');
        } else if (tournament.seats_left === 0) {
            text('upcoming-status', 'Seats filled · awaiting tournament start');
        } else {
            text('upcoming-status', 'Registration open');
        }
    }

    function updateClock() {
        const deadline=state.payload && state.payload.turn_deadline; const clock=$('turn-clock');
        if (!deadline) { clock.textContent='--:--'; clock.classList.remove('danger'); return; }
        const left=Math.max(0,Math.ceil((new Date(deadline).getTime()-Date.now())/1000));
        clock.textContent=`${String(Math.floor(left/60)).padStart(2,'0')}:${String(left%60).padStart(2,'0')}`; clock.classList.toggle('danger',left<=15);
    }

    function render({player, ...payload}) {
        const previous = state.payload;
        const sameMatch = !!payload.match_id && previous?.match_id === payload.match_id;
        if (!sameMatch) {
            state.selections = [[], []];
            state.sceneAfter = 0;
        }
        const move = payload.table_move;
        const newMove = sameMatch && move && previous.table_move?.id !== move.id;
        const animate = newMove && visibleScene === 'gameplay'
            && payload.settings.animations_enabled && !reducedMotion.matches;
        const sources = animate ? moveSources(move) : [];
        if (newMove) state.selections = [[], []];
        if (animate) state.sceneAfter = Date.now() + 750;
        state.payload = payload;
        playerControls?.sync(player ? {player, room_code:payload.room_code, phase:payload.phase,
            trail_value:payload.trail_value, status:payload.status} : null);
        prepareAudio();
        if ((!sameMatch && payload.scene === 'intro')
                || (previous && !sameMatch && payload.scene === 'gameplay')) playSound('start');
        if (payload.upcoming_tournament) renderUpcoming(payload.upcoming_tournament);
        const players=payload.players || [{name:'Challenger'},{name:'Challenger'}];
        text('live-tournament',payload.tournament_name || 'uMshova Dealuxe Live');
        text('live-round',payload.round_name ? `${payload.round_name} · MATCH ${payload.match_number}` : 'STANDBY');
        players.forEach((player, seat) => {
            text('player-name-' + seat, player.name);
            text('player-cards-' + seat, player.hand_count == null ? 'HAND HIDDEN' : player.hand_count + ' CARDS REMAINING');
            text('player-score-' + seat, player.score ?? '—');
            text('avatar-' + seat, initials(player.name));
            renderHand(seat, player, payload);
        });
        document.querySelectorAll('.player-zone').forEach((el,seat)=>el.classList.toggle('active',payload.turn_actor===seat));
        const yourTurn = player && payload.turn_actor === player.seat && payload.status === 'in_progress';
        text('turn-banner', yourTurn ? 'YOUR TURN' : payload.turn_actor === 0 ? `${players[0].name} TO PLAY`
            : payload.turn_actor === 1 ? `${players[1].name} TO PLAY` : 'MATCH CONTROL');
        text('phase-label',String(payload.phase||payload.status||'standby').replaceAll('_',' ').toUpperCase());
        const event=(payload.events||[]).at(-1); text('activity-text',event?event.text:'The live table is ready.');
        const area = renderPlayed(payload);
        if (animate) animateMove(move, sources, area, previous, payload);
        if (newMove) playMoveSound(move, previous, payload);
        updateClock();
        const sponsor=payload.settings||{}; text('sponsor-name',sponsor.sponsor_name||'uMshova Dealuxe');
        const logo=$('sponsor-logo'); if(sponsor.sponsor_logo_url){logo.src=sponsor.sponsor_logo_url;logo.hidden=false}else{logo.hidden=true;logo.removeAttribute('src')}
        document.body.classList.toggle('animations-off',sponsor.animations_enabled===false);
        text('intro-player-0',players[0].name); text('intro-player-1',players[1].name); text('intro-round',payload.round_name||'TOURNAMENT MATCH');
        const winner=payload.winner_index==null?null:players[payload.winner_index]; text('winner-name',winner&&winner.name); text('champion-name',winner&&winner.name); text('championship-name',payload.tournament_name);
        renderResultHand($('winner-hand'), payload.scene === 'winner' ? payload.winner_hand : null);
        renderResultHand($('champion-hand'), payload.scene === 'championship' ? payload.winner_hand : null);
        const remaining = state.sceneAfter - Date.now();
        if (remaining > 0 && isResultScene(payload.scene) && !isResultScene(visibleScene)) {
            showScene('gameplay');
            setTimeout(() => {
                if (state.payload === payload) showScene(payload.scene, sameMatch);
            }, remaining);
        } else {
            showScene(player && payload.scene === 'intro' ? 'gameplay' : (payload.scene || 'standby'), sameMatch);
        }
    }

    let requestNumber = 0;
    let latestRendered = 0;
    let active = true;
    let playerEndpoint = !!playerControls;
    async function refresh() {
        const request = ++requestNumber;
        const privateRequest = playerEndpoint;
        try {
            const options = {cache:'no-store', credentials:'same-origin'};
            let response = await fetch(privateRequest ? '/api/live/player' : '/api/live', options);
            if (privateRequest && response.status === 401) {
                if (!active || request < latestRendered) return;
                latestRendered = request;
                playerEndpoint = false;
                hidePrivateHand();
                response = await fetch('/api/live', options);
            }
            if (!response.ok) throw new Error('Live table unavailable');
            const payload = await response.json();
            if (!active || request < latestRendered) return;
            if (!playerEndpoint) delete payload.player;
            latestRendered = request;
            render(payload);
        } catch (_) {
            if (!active || request < latestRendered) return;
            latestRendered = request;
            hidePrivateHand();
            text('activity-text', 'Reconnecting to the live table…');
        }
    }
    function hidePrivateHand() {
        if (!playerControls?.view) return;
        playerControls.sync(null);
        state.payload.players.forEach((player, seat) => renderHand(seat, player, state.payload));
    }
    if(socket){ socket.on('connect',()=>{ $('connection-state').textContent='LIVE LINK'; $('connection-state').classList.add('online'); socket.emit('watch_live'); refresh(); }); socket.on('disconnect',()=>{$('connection-state').textContent='RECONNECTING';$('connection-state').classList.remove('online')}); socket.on('live_refresh',()=>setTimeout(refresh,100)); socket.on('live_selection',data=>{
        if (data.room_code !== state.payload?.room_code || ![0, 1].includes(data.seat)) return;
        const positions = data.positions || [];
        if (!isResultScene(visibleScene) && positions.some(position => !state.selections[data.seat].includes(position))) {
            playSound('pick');
        }
        state.selections[data.seat] = positions;
        applySelections(data.seat);
    }); }
    refresh();
    const polling = setInterval(refresh, 5000);
    const clock = setInterval(updateClock, 250);
    window.addEventListener('pagehide', () => {
        active = false;
        hidePrivateHand();
        if (socket) { socket.emit('leave_live'); socket.disconnect(); }
        clearInterval(polling);
        clearInterval(clock);
    });
    window.addEventListener('pageshow', event => { if (event.persisted) window.location.reload(); });
}());
