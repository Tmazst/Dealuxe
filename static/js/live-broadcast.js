(function () {
    'use strict';
    const root = document.getElementById('live-broadcast');
    const transports = JSON.parse(root.dataset.transports || '["polling","websocket"]');
    const broadcastOnly = root.hasAttribute('data-broadcast-only');
    const platformRoom = root.dataset.platformArenaRoom;
    const platformOrigins = platformRoom ? [window.location.origin, ...JSON.parse(root.dataset.platformOrigins || '[]')] : [];
    let platformTicket = platformRoom ? new URLSearchParams(location.hash.slice(1)).get('socket_ticket') : null;
    if (platformRoom && platformTicket) history.replaceState(null, '', location.pathname + location.search);
    const arenaApiSuffix = root.dataset.tournamentId
        ? '?tournament_id=' + encodeURIComponent(root.dataset.tournamentId) : '';
    const state = {
        payload: null, playerSeat: null, selections: [[], []], tableKey: null, sceneAfter: 0,
    };
    const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
    const socket = window.io ? io({transports, reconnection:true, reconnectionAttempts:Infinity,
        ...(platformRoom ? {auth:{facebook_ticket:platformTicket}, autoConnect:!!platformTicket} : {})}) : null;
    if (platformRoom) window.addEventListener('message', event => {
        if (event.source !== window.parent || !platformOrigins.includes(event.origin) ||
                event.data?.type !== 'umshova:match-ticket' || event.data.room_code !== platformRoom ||
                typeof event.data.ticket !== 'string') return;
        platformTicket = event.data.ticket;
        if (socket) {
            socket.auth = {facebook_ticket:platformTicket};
            if (!socket.connected) socket.connect();
        }
        refresh();
    });
    const $ = id => document.getElementById(id);
    const playerControls = window.createLiveArenaPlayer?.({root, socket, refresh, applySelections});
    const text = (id, value) => { const el=$(id); if(el) el.textContent=value == null ? '' : value; };
    function setAssignmentPending(pending) {
        ['assigned-start-arena', 'assigned-start-game'].forEach(id => {
            const button = $(id);
            if (button) button.disabled = pending;
        });
    }
    async function startAssignedMatch(destination) {
        const assignment = state.payload?.assignment;
        if (!assignment?.tournament_id || !assignment?.match_id) return;
        setAssignmentPending(true);
        text('assigned-action-status', 'Starting your match…');
        try {
            const response = await fetch(`/api/tournaments/${encodeURIComponent(assignment.tournament_id)}/matches/${encodeURIComponent(assignment.match_id)}/start`, {
                method:'POST', headers:{'Content-Type':'application/json'}, credentials:'same-origin',
            });
            const result = await response.json();
            if (!response.ok || result.error || !result.room_code) {
                throw new Error(result.error || 'Unable to start the match');
            }
            if (destination === 'game') {
                window.location.href = `/game/${encodeURIComponent(result.room_code)}`;
                return;
            }
            text('assigned-action-status', 'Match started. Opening your Live Arena table…');
            await refresh();
        } catch (error) {
            text('assigned-action-status', error.message || 'Unable to start the match');
        } finally {
            setAssignmentPending(false);
        }
    }
    const initials = name => String(name || 'P').split(/\s+/).slice(0,2).map(p=>p[0]).join('').toUpperCase();
    function renderAvatar(slot, url, name) {
        text('avatar-fallback-' + slot, initials(name));
        const image = $('avatar-image-' + slot);
        const fallback = $('avatar-fallback-' + slot);
        if (!image || !fallback) return;
        if (!url) {
            image.hidden = true;
            fallback.hidden = false;
            image.removeAttribute('src');
            image.dataset.url = '';
            return;
        }
        if (image.dataset.url !== url) {
            image.hidden = true;
            fallback.hidden = false;
            image.onload = () => { image.hidden = false; fallback.hidden = true; };
            image.onerror = () => { image.hidden = true; fallback.hidden = false; };
            image.dataset.url = url;
            image.src = url;
        }
        if (image.complete && image.naturalWidth > 0) {
            image.hidden = false;
            fallback.hidden = true;
        }
    }
    // Keep game and transport seats intact. Only the screen positions change.
    const displaySlot = seat => state.playerSeat === 0 ? 1 - seat : seat;
    const handForSeat = seat => $('hand-' + displaySlot(seat));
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
        const hand = handForSeat(seat);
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
                if (platformRoom && mine) {
                    el.setAttribute('role', 'button');
                    el.setAttribute('aria-pressed', 'false');
                    el.tabIndex = 0;
                    el.addEventListener('click', () => playerControls.selectCard(index));
                    el.addEventListener('keydown', event => {
                        if (event.key !== 'Enter' && event.key !== ' ') return;
                        event.preventDefault();
                        event.stopPropagation();
                        playerControls.selectCard(index);
                    });
                }
                const offset = index - (cards.length - 1) / 2;
                el.style.setProperty('--hand-offset', offset * Math.min(13, 75 / cards.length) + '%');
                el.style.setProperty('--card-rotation', offset * Math.min(5, 28 / cards.length) + 'deg');
                return el;
            }));
        }
        Array.from(hand.children).forEach((card, index) => {
            card.classList.toggle('penalty-locked', Boolean(mine && view.penalty_locked_indices?.includes(index)));
        });
        applySelections(seat);
    }

    function applySelections(seat) {
        const mine = playerControls?.view?.seat === seat;
        const positions = mine ? playerControls.selection : state.selections[seat];
        const focusedCard = mine ? playerControls.focusedCard : null;
        Array.from(handForSeat(seat).children).forEach((card, position) => {
            card.classList.toggle('selected', positions.includes(position));
            if (platformRoom && mine) card.setAttribute('aria-pressed', String(positions.includes(position)));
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
        draw: [
            ['triangle', 420, 640, 0, 0.13, 0.10],
            ['sine', 690, 980, 0.065, 0.24, 0.14],
        ],
        start: [
            ['sine', 620, 620, 0, 0.25, 0.09],
            ['triangle', 930, 930, 0.105, 0.36, 0.07],
        ],
        end: [
            ['sine', 523, 523, 0, 0.35, 0.11],
            ['sine', 659, 659, 0.18, 0.35, 0.10],
            ['sine', 784, 784, 0.36, 0.48, 0.10],
        ],
        referee: [
            ['sine', 760, 1140, 0, 0.16, 0.10],
            ['sine', 980, 740, 0.21, 0.19, 0.08],
        ],
    };
    const audioButton = $('live-audio-unlock');
    const music = $('arena-music');
    music.volume = 0.12;
    const musicSource = music.canPlayType('audio/ogg; codecs="vorbis"')
        ? music.dataset.srcOgg : music.dataset.srcMp3;
    const Audio = window.AudioContext || window.webkitAudioContext;
    const audioPreference = broadcastOnly ? 'umshova:broadcast-muted' : 'umshova:arena-muted';
    const soundAvailable = () => !broadcastOnly || state.payload?.settings.sound_enabled;
    let audioContext, audioOutput;
    let muted = false;
    try { muted = localStorage.getItem(audioPreference) === '1'; }
    catch (_) { /* Keep the toggle usable without storage. */ }

    function playMusic() {
        if (!music.paused) return;
        if (!music.src) music.src = musicSource;
        music.play().catch(() => { /* A later interaction can retry. */ });
    }

    function syncAudioButton() {
        const available = Boolean(Audio && soundAvailable());
        audioButton.hidden = !available;
        if (audioOutput) audioOutput.gain.value = available && !muted ? 2.5 : 0;
        if ((!available || muted) && !music.paused) music.pause();
        else if (available && !muted && audioContext?.state === 'running') playMusic();
        const label = muted ? 'Unmute sound' : audioContext?.state === 'running' ? 'Mute sound' : 'Enable audio';
        if (audioButton.textContent !== label) audioButton.textContent = label;
    }

    async function resumeAudio() {
        if (!Audio || !soundAvailable() || muted) return;
        try {
            if (!audioContext) {
                audioContext = new Audio();
                audioOutput = audioContext.createGain();
                audioOutput.connect(audioContext.destination);
                audioContext.addEventListener('statechange', syncAudioButton);
            }
            const resumed = audioContext.state === 'running' ? Promise.resolve() : audioContext.resume();
            // Start the media element during the same user gesture that unlocks Web Audio.
            playMusic();
            await resumed;
        } catch (_) {
            // The visual arena can continue if audio is unavailable.
        }
        syncAudioButton();
    }

    function playSound(cue) {
        if (muted || !soundAvailable() || audioContext?.state !== 'running') return;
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
            envelope.connect(audioOutput);
            oscillator.addEventListener('ended', () => {
                oscillator.disconnect();
                envelope.disconnect();
            }, {once:true});
            oscillator.start(start);
            oscillator.stop(stop);
        }
    }
    window.playOfficialCue = () => playSound('referee');

    function unlockOnInteraction(event) {
        if (event.target !== audioButton) resumeAudio();
    }

    document.addEventListener('keydown', unlockOnInteraction, true);
    document.addEventListener('click', unlockOnInteraction, true);
    audioButton.addEventListener('click', async (event) => {
        muted = !muted && audioContext?.state === 'running';
        try { localStorage.setItem(audioPreference, muted ? '1' : '0'); }
        catch (_) { /* The preference still applies for this page. */ }
        syncAudioButton();
        if (event.detail > 0 && playerControls?.view) audioButton.blur();
        if (!muted) {
            await resumeAudio();
            playSound('pick');
        }
    });

    function drewCard(move, previous, payload) {
        if (typeof move.drew_card === 'boolean') return move.drew_card;
        // Compatibility with a draw already recorded before this update.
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
        const hand = handForSeat(move.seat);
        const selected = Array.from(hand.querySelectorAll('.selected'));
        const cards = selected.length ? selected : Array.from(hand.children).slice(-3);
        return cards.map(card => card.getBoundingClientRect());
    }

    function animateMove(move, sources, area) {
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

    let drawFeedbackTimer = null;
    let drawnCard = null;
    function clearDrawFeedback() {
        clearTimeout(drawFeedbackTimer);
        $('draw-stack').classList.remove('draw-feedback-active');
        $('draw-feedback').hidden = true;
        drawnCard?.classList.remove('just-drawn');
        drawnCard = null;
    }

    function showDrawFeedback(move, payload, animate) {
        clearDrawFeedback();
        const pile = $('draw-stack');
        const notice = $('draw-feedback');
        const name = payload.players[move.seat].name;
        notice.hidden = false;
        notice.textContent = state.playerSeat === move.seat ? 'You drew a card' : name + ' drew a card';
        void pile.offsetWidth;
        pile.classList.add('draw-feedback-active');
        drawnCard = handForSeat(move.seat).lastElementChild;
        drawnCard?.classList.add('just-drawn');
        if (animate) flyCard(pile.querySelector('.card-back').getBoundingClientRect(), drawnCard, false);
        drawFeedbackTimer = setTimeout(clearDrawFeedback, 1450);
    }

    function renderUpcoming(tournament) {
        text('upcoming-name', tournament.name);
        text('upcoming-host', tournament.host);
        window.PlayerCredit?.set($('player-credit-upcoming'), tournament.host_credit);
        text('upcoming-joined', tournament.joined);
        text('upcoming-left', tournament.seats_left);
        const progress = $('upcoming-progress');
        progress.max = tournament.capacity;
        progress.value = tournament.joined;
        if (tournament.started) {
            text('upcoming-status', 'Waiting for the next match');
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

    let ruledMatchId = null;
    let rulingOpen = false;
    function render({player, player_seat: playerSeat = player?.seat ?? null, ...payload}) {
        const previous = state.payload;
        const sameMatch = !!payload.match_id && previous?.match_id === payload.match_id;
        if (!sameMatch) {
            state.selections = [[], []];
            state.sceneAfter = 0;
            clearDrawFeedback();
        }
        const move = payload.table_move;
        const newMove = sameMatch && move && previous.table_move?.id !== move.id;
        const animate = newMove && visibleScene === 'gameplay' && state.playerSeat === playerSeat
            && payload.settings.animations_enabled && !reducedMotion.matches;
        const sources = animate && move.action !== 'draw' ? moveSources(move) : [];
        if (newMove) state.selections = [[], []];
        if (animate) state.sceneAfter = Date.now() + 750;
        state.playerSeat = playerSeat;
        state.payload = payload;
        playerControls?.sync(player ? {player, room_code:payload.room_code, phase:payload.phase,
            trail_value:payload.trail_value, status:payload.status} : null);
        window.advancedGameUI?.sync({state: payload, player, playerSeat, room: payload.room_code,
            turnDeadline: payload.turn_deadline, gameSocket: socket, arena: true});
        window.activeGameRollUI?.sync({state: payload, playerSeat, room: payload.room_code,
            gameSocket: socket});
        window.gameOfficial?.showRollNotice({state: payload, socket, player: payload.player,
            room: payload.room_code});
        document.body.classList.toggle('animations-off', payload.settings.animations_enabled === false);
        syncAudioButton();
        if ((!sameMatch && payload.scene === 'intro')
                || (previous && !sameMatch && payload.scene === 'gameplay')) playSound('start');
        if (payload.upcoming_tournament) renderUpcoming(payload.upcoming_tournament);
        if (payload.assignment) {
            text('assigned-name', payload.assignment.name);
            text('assigned-opponent', 'Opponent: ' + payload.assignment.opponent);
            window.PlayerCredit?.set($('player-credit-assigned'), payload.assignment.opponent_credit);
            $('assigned-bracket').href = payload.assignment.bracket_url;
        }
        if (player && payload.room_code && !platformRoom) {
            $('arena-standard-game-link').href = `/game/${encodeURIComponent(payload.room_code)}`;
            $('arena-player-bracket-link').href = `/tournaments/${encodeURIComponent(payload.tournament_id)}/bracket`;
        }
        const players=payload.players || [{name:'Challenger'},{name:'Challenger'}];
        text('live-tournament',payload.tournament_name || 'uMshova Dealuxe Live');
        text('live-round',payload.round_name ? `${payload.round_name} · MATCH ${payload.match_number} · LEVEL ${Number(payload.game_level) === 2 ? '2 ADVANCED' : '1 BASIC'}` : 'STANDBY');
        players.forEach((entrant, seat) => {
            const slot = displaySlot(seat);
            text('player-label-' + slot, playerSeat === null ? (seat === 0 ? 'PLAYER A' : 'PLAYER B')
                : seat === playerSeat ? 'YOU' : 'OPPONENT');
            text('player-name-' + slot, entrant.name);
            window.PlayerCredit?.set($('player-credit-' + slot), entrant.credit, true);
            text('player-cards-' + slot, entrant.hand_count == null ? 'HAND HIDDEN' : entrant.hand_count + ' CARDS REMAINING');
            text('player-score-' + slot, entrant.score ?? '—');
            renderAvatar(slot, entrant.avatar_url, entrant.name);
            const zone = $('player-zone-' + slot);
            zone.classList.toggle('active', payload.turn_actor === seat);
            zone.classList.toggle('local-seat', playerSeat === seat);
            renderHand(seat, entrant, payload);
        });
        const yourTurn = player && payload.turn_actor === player.seat && payload.status === 'in_progress';
        text('turn-banner', yourTurn ? 'YOUR TURN' : payload.turn_actor === 0 ? `${players[0].name} TO PLAY`
            : payload.turn_actor === 1 ? `${players[1].name} TO PLAY` : 'MATCH CONTROL');
        text('phase-label',String(payload.phase||payload.status||'standby').replaceAll('_',' ').toUpperCase());
        const event=(payload.events||[]).at(-1); text('activity-text',event?event.text:'The live table is ready.');
        const area = renderPlayed(payload);
        if (newMove && move.action === 'draw' && drewCard(move, previous, payload)) {
            showDrawFeedback(move, payload, animate);
            state.sceneAfter = Date.now() + 1000;
        } else if (animate && move.action !== 'draw') {
            animateMove(move, sources, area);
        }
        if (newMove) playMoveSound(move, previous, payload);
        updateClock();
        const sponsor=payload.settings||{}; text('sponsor-name',sponsor.sponsor_name||'uMshova Dealuxe');
        const logo=$('sponsor-logo'); if(sponsor.sponsor_logo_url){logo.src=sponsor.sponsor_logo_url;logo.hidden=false}else{logo.hidden=true;logo.removeAttribute('src')}
        text('intro-player-0',players[0].name); text('intro-player-1',players[1].name); text('intro-round',payload.round_name||'TOURNAMENT MATCH');
        window.PlayerCredit?.set($('player-credit-intro-0'), players[0].credit);
        window.PlayerCredit?.set($('player-credit-intro-1'), players[1].credit);
        const winner=payload.winner_index==null?null:players[payload.winner_index]; text('winner-name',winner&&winner.name); text('champion-name',winner&&winner.name); text('championship-name',payload.tournament_name);
        window.PlayerCredit?.set($('player-credit-winner'), winner?.credit);
        window.PlayerCredit?.set($('player-credit-champion'), winner?.credit);
        renderResultHand($('winner-hand'), payload.scene === 'winner' ? payload.winner_hand : null);
        renderResultHand($('champion-hand'), payload.scene === 'championship' ? payload.winner_hand : null);
        if (isResultScene(payload.scene) && payload.official_ruling && playerSeat !== null
                && ruledMatchId !== payload.match_id && !rulingOpen && window.gameOfficial) {
            rulingOpen = true;
            const ruling = payload.official_ruling;
            const penalties = (ruling.penalties || []).map((item) => `${item.player}: ${item.reason} ${item.ruling}`).join(' ');
            window.gameOfficial.show({title: ruling.title, message: ruling.message, penalty: penalties,
                onClose: () => { rulingOpen = false; ruledMatchId = payload.match_id; showScene(payload.scene, true); }});
        }
        if (rulingOpen) { showScene('gameplay'); return; }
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
            if (platformRoom) options.headers = {'Authorization': 'Bearer ' + (platformTicket || '')};
            let response = await fetch(platformRoom ? `/api/platform/facebook/arena/${encodeURIComponent(platformRoom)}/state`
                : (privateRequest ? '/api/arena/player' : '/api/arena') + arenaApiSuffix, options);
            if (privateRequest && response.status === 401) {
                if (!active || request < latestRendered) return;
                latestRendered = request;
                hidePrivateHand();
                if (platformRoom) {
                    window.parent.postMessage({type:'umshova:request-ticket', room_code:platformRoom}, '*');
                    return;
                }
                playerEndpoint = false;
                response = await fetch('/api/arena' + arenaApiSuffix, options);
            }
            if (!response.ok) throw new Error('Live table unavailable');
            const payload = await response.json();
            if (!active || request < latestRendered) return;
            if (!playerEndpoint) {
                delete payload.player;
                delete payload.player_seat;
                delete payload.assignment;
            }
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
        state.payload?.players?.forEach((player, seat) => renderHand(seat, player, state.payload));
    }
    $('assigned-start-arena')?.addEventListener('click', () => startAssignedMatch('arena'));
    $('assigned-start-game')?.addEventListener('click', () => startAssignedMatch('game'));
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
