

let gameId = null;
let focusedCardIndex = null;
let selectedCardIndex = null;
let currentState = null;
let gameMode = null
let myPlayer = null;
let contZone = null;
let currBalance = null;
// Local player index (0 or 1). For multiplayer this may be set by the client helper.
let localPlayerIndex = 0;

// Expose setter so multiplayer-client can configure which index is 'me'
window.setLocalPlayerIndex = function(i) {
    localPlayerIndex = Number(i) || 0;
    console.log('[UI] localPlayerIndex set to', localPlayerIndex);
};

// The room code that tells game.js to route actions over the socket. Tournament
// pages set window.tournamentRoomCode before the socket connects, and the
// reconnect flow stores it on window.currentMultiplayer.room_code once the
// first game_update arrives. Fall back to either so a tournament match never
// drops to the single-player REST endpoints (which run the local AI).
function getMultiplayerRoomCode() {
    return (window.currentMultiplayer && window.currentMultiplayer.room_code)
        || window.tournamentRoomCode || null;
}

// Store previous card counts to detect changes
let previousCardCounts = { me: null, opponent: null };

// Request locking to prevent duplicate/concurrent actions
let isRequestInProgress = false;

// Raised card for attack (new click-to-raise mechanism)
let raisedCardIndex = null;

// Defense selection state (when human defends)
let defenseSelected = []; // holds up to three indices
let pendingOpponentAttack = null;
let lastDisplayedAttack = null;
// track each player's max observed hand size to compute progress
let playerMaxSeen = {};

/* -----------------------------
   GAME CREATION
----------------------------- */

async function createGame(mode = "human_vs_ai") {
    const res = await fetch("/api/game/create", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ 
            mode: mode,
            card_count: parseInt(sessionStorage.getItem('card_count')) || 6
        })
    });

    const data = await res.json();
    gameId = data.game_id;
    gameMode = data.mode;
    myPlayer = data.my_player;

    console.log("[FRONTEND] Game created:", gameId);
    console.log("My Player Name: ",myPlayer.name, " Hand: ",myPlayer.hand)
    await fetchState();
    await fetchPlayerDetails();
}

/* -----------------------------
    PLAYER DETAILS FETCH
----------------------------- */
async function fetchPlayerDetails() {
    if (!gameId) return null;
    // fetchState();
    try {
        const res = await fetch(`/api/game/${gameId}/player_details`);
        const data = await res.json();
        console.log("[FRONTEND] Player details:", data);

        if (!data || !Array.isArray(data.players) || data.players.length === 0) return null;

        // 1) Trust the server-provided my_player when present — the backend knows
        //    which seat the requesting user holds (multiplayer/tournament rooms).
        let found = null;
        if (data.my_player && typeof data.my_player.id === 'number') {
            found = data.players.find(p => p.id === data.my_player.id) || data.my_player;
        }

        // 2) Match by name if we already have myPlayer from createGame
        if (!found && myPlayer && myPlayer.name) {
            found = data.players.find(p => p.name === myPlayer.name);
        }

        // 3) Respect the socket-provided local player index
        if (!found && typeof localPlayerIndex === 'number' && data.players[localPlayerIndex]) {
            found = data.players[localPlayerIndex];
        }

        // Fallback: use first player
        if (!found) found = data.players[0];

        myPlayer = found;
        return myPlayer;
    } catch (e) {
        console.error('Failed to fetch player details', e);
        return null;
    }
}

// await fetchPlayerDetails();

/* -----------------------------
   STATE FETCH
----------------------------- */

async function fetchState() {
    if (!gameId) return;
    console.log("Checking Game State");
    const res = await fetch(`/api/game/${gameId}/state`);
    const state = await res.json();

    currentState = state;
    await renderState(state);
    // render any engine UI log messages (state.ui_log may be present)
    if (state.ui_log && Array.isArray(state.ui_log)) renderComments(state.ui_log);
    // refresh leaderboard after we update state
    fetchLeaderboard();
    await updateAgent(state);
}

async function fetchLeaderboard() {
    if (!gameId) return;
    try {
        const res = await fetch(`/api/game/${gameId}/leaderboard`);
        const data = await res.json();
        renderLeaderboard(data);
    } catch (e) {
        console.error('Failed to fetch leaderboard', e);
    }
}

function renderLeaderboard(data) {
    const container = document.getElementById('leaderboard-list');
    if (!container) return;
    container.innerHTML = '';
    const myPlayerScoreB = document.getElementById('card-count-me');
    const myOpponentScoreB = document.getElementById('card-count-opponent');


    data.players.forEach((p,i) => {
        const row = document.createElement('div');
        row.className = 'row';

        if (data.attacker === p.id) row.classList.add('attacker');
        if (data.defender === p.id) row.classList.add('defender');

        const left = document.createElement('div');
        left.className = 'player-left';
        left.innerHTML = `<div class="icon">` + (data.attacker === p.id ? '<i class="fa-solid fa-crosshairs"></i>' : (data.defender === p.id ? '<i class="fa-solid fa-shield-halved"></i>' : '<i class="fa-solid fa-user"></i>')) + `</div><div>${p.name}</div>`;

        const right = document.createElement('div');
        right.innerHTML = `<div class="role-badge">${p.hand_count} cards</div>`;

        // Map player ids to local/opponent using localPlayerIndex
        if (p.id === localPlayerIndex) {
            if (previousCardCounts.me !== null && previousCardCounts.me !== p.hand_count) {
                myPlayerScoreB.classList.add('flash-update');
                setTimeout(() => myPlayerScoreB.classList.remove('flash-update'), 700);
            }
            myPlayerScoreB.textContent = p.hand_count;
            previousCardCounts.me = p.hand_count;
        } else {
            if (previousCardCounts.opponent !== null && previousCardCounts.opponent !== p.hand_count) {
                myOpponentScoreB.classList.add('flash-update');
                setTimeout(() => myOpponentScoreB.classList.remove('flash-update'), 500);
            }
            myOpponentScoreB.textContent = p.hand_count;
            previousCardCounts.opponent = p.hand_count;
        }

        row.appendChild(left);
        row.appendChild(right);
        container.appendChild(row);
    });
    // update visual progress bars based on player counts
    updateProgressBars(data);
}

function updateProgressBars(data) {
    if (!data || !Array.isArray(data.players)) return;
    const container = document.getElementById('leader-progess-bars-cont');
    if (!container) return;

    // map players by index for stable ordering
    const players = data.players;
    // update max-seen counts
    players.forEach(p => {
        const key = String(p.id);
        const val = p.hand_count || 0;
        if (!playerMaxSeen[key] || playerMaxSeen[key] < val) playerMaxSeen[key] = val;
    });

    // pick two display containers inside leader-progess-bars-cont
    const userCont = container.querySelector('.user-progress-bar-cont');
    const oppCont = container.querySelector('.opponent-progress-bar-cont');

    // Use first two players if present
    const leftPlayer = players[0] || null;
    const rightPlayer = players[1] || players[0] || null;

    function updateCont(cont, player) {
        if (!cont || !player) return;
        const key = String(player.id);
        const maxSeen = playerMaxSeen[key] || Math.max(1, player.hand_count || 1);
        const current = player.hand_count || 0;
        const percent = Math.round(((maxSeen - current) / Math.max(1, maxSeen)) * 100);

        const fill = cont.querySelector('.user-progress-fill') || cont.querySelector('.user-progress-fill');
        const text = cont.querySelector('.user-progress-text');
        if (fill) {
            fill.style.width = percent + '%';
        }
        if (text) text.textContent = percent + '%';
        // winner = player with fewer cards
        const other = (player === leftPlayer) ? rightPlayer : leftPlayer;
        if (other) {
            if (player.hand_count < other.hand_count) {
                fill && fill.classList.add('winner');
                fill && fill.classList.remove('loser');
                cont.classList.add('winner');
                cont.classList.remove('loser');
            } else {
                fill && fill.classList.remove('winner');
                fill && fill.classList.add('loser');
                cont.classList.remove('winner');
                cont.classList.add('loser');
            }
        }
    }

    updateCont(userCont, leftPlayer);
    updateCont(oppCont, rightPlayer);
}

async function updateAgent(state) {
    const text = document.getElementById('agent-text');
    if (!text) return;
    const writeAgent = (message, channel = 'gameplay') => {
        if (window.hybridPanel) {
            window.hybridPanel.setMessage(channel, message);
        } else {
            text.textContent = message;
        }
    };

    if (!state) {
        writeAgent("Waiting for game state...", 'status');
        return;
    }

    const phase = state.phase;
    const attacker = state.attacker;
    const defender = state.defender;
    const attackCard = state.attack_card;
    
    console.log("[FRONTEND] updateAgent called with phase:", phase);

    if (phase === 'ATTACK') {
        if (attacker === localPlayerIndex) {
            writeAgent(state.game_level === 2
                ? 'Attack with a 4–13 card. Drawing adds one card and passes your turn. Claim only after a winning move.'
                : state.can_draw_to_attack
                ? 'You have no attack card. Draw to continue.'
                : 'It’s your turn to attack. Choose a card with a value of 4–13.');
        } else {
            writeAgent(`Opponent is deciding their attack...`);
        }
    } else if (phase === 'DEFENSE') {
        if (defender === localPlayerIndex) {
            writeAgent(state.game_level === 2 && state.claim_submitted
                ? `Ref Mvelo: defend ${attackCard} within seven seconds or the attacker wins. Drawing awards the attacker the win.`
                : `Defend against ${attackCard}. Choose two or three cards whose values sum to it, or draw.`);
        } else if (state.game_level === 2 && state.claim_eligible === localPlayerIndex && !state.claim_submitted) {
            writeAgent('Your hand can win. Press Claim before the defender responds.');
        } else {
            writeAgent(`Waiting for opponent to defend against ${attackCard}...`);
        }
    } else if (phase === 'SETUP') {
        writeAgent('Choose your starting ranks. Ref Mvelo will fill any unconfirmed slots after 30 seconds.');
    } else if (phase === 'CLAIM') {
        writeAgent(state.claim_eligible === localPlayerIndex
            ? 'Press Claim within seven seconds to secure your win.'
            : 'Waiting for your opponent to claim their win.');
    } else if (phase === 'RULE_8') {
        writeAgent('Rule 8: follow the Trail controls.');
    } else if (phase === 'GAME_OVER') {
        writeAgent(`Game over. Check results in the leaderboard.`);
        console.log("[FRONTEND] Game over detected, showing modal");
        showGameModal();
    } else {
        writeAgent(`Phase: ${phase}`);
    }

    // Update a simple turn indicator in the header
    try {
        let turnIndicator = document.getElementById('turn-indicator');
        const controls = document.querySelector('.site-header .controls');
        if (!turnIndicator && controls) {
            const span = document.createElement('span');
            span.id = 'turn-indicator';
            span.className = 'turn-indicator';
            controls.appendChild(span);
            turnIndicator = span;
        }
        if (turnIndicator) {
            const myTurn = state.turn_actor === localPlayerIndex;
            setTurnIndicatorLabel(myTurn ? 'Your Turn' : 'Opponent Turn');
            turnIndicator.classList.toggle('your-turn', myTurn);
            turnIndicator.classList.toggle('opponent-turn', !myTurn);
        }
    } catch (e) {
        // non-fatal
    }
}

/* -----------------------------
   TURN COUNTDOWN TIMER + NOTICES
----------------------------- */

let turnCountdownTimer = null;

function setTurnIndicatorLabel(text) {
    const indicator = document.getElementById('turn-indicator');
    if (!indicator) return;
    let label = indicator.querySelector('.turn-label');
    if (!label) {
        indicator.textContent = '';
        label = document.createElement('span');
        label.className = 'turn-label';
        indicator.appendChild(label);
    }
    label.textContent = text;
}

function startTurnCountdown(deadlineIso, isMyTurn) {
    stopTurnCountdown(true);
    const indicator = document.getElementById('turn-indicator');
    if (!indicator || !deadlineIso) return;
    // Legacy server timestamps without an offset are UTC, not browser local time.
    const source = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(deadlineIso) ? deadlineIso : deadlineIso + 'Z';
    const deadline = Date.parse(source);
    if (!Number.isFinite(deadline)) return;
    if (!indicator.querySelector('.turn-label')) setTurnIndicatorLabel(isMyTurn ? 'Your Turn' : 'Opponent Turn');
    const timer = document.createElement('span');
    timer.className = 'turn-countdown';
    timer.setAttribute('aria-hidden', 'true');
    indicator.appendChild(timer);
    indicator.classList.add('visible');
    const tick = () => {
        const remaining = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
        const value = Math.floor(remaining / 60) + ':' + String(remaining % 60).padStart(2, '0');
        timer.textContent = remaining ? '⏱ ' + value : '0:00 · Updating turn…';
        indicator.classList.toggle('urgent', remaining <= 10);
        if (!remaining && turnCountdownTimer) {
            clearInterval(turnCountdownTimer);
            turnCountdownTimer = null;
        }
    };
    turnCountdownTimer = setInterval(tick, 1000);
    tick();
}

function stopTurnCountdown(hideTimer) {
    if (turnCountdownTimer) clearInterval(turnCountdownTimer);
    turnCountdownTimer = null;
    const indicator = document.getElementById('turn-indicator');
    if (indicator) {
        indicator.classList.remove('urgent');
        indicator.querySelectorAll('.turn-countdown').forEach(el => el.remove());
    }
    const oldTimer = document.getElementById('turn-timer');
    if (oldTimer) oldTimer.style.display = 'none';
}

function showTurnTimeoutBanner(message) {
    const el = document.getElementById('turn-timeout-banner');
    if (!el) return;
    el.textContent = message;
    el.style.display = 'block';
    clearTimeout(el._hideTimer);
    el._hideTimer = setTimeout(() => { el.style.display = 'none'; }, 7000);
}

function hideTurnTimeoutBanner() {
    const el = document.getElementById('turn-timeout-banner');
    if (!el) return;
    clearTimeout(el._hideTimer);
    el.style.display = 'none';
    el.textContent = '';
}

function showSocketReconnectNotice() {
    const el = document.getElementById('turn-timeout-banner');
    if (el) {
        el.textContent = '🔌 Connection lost — reconnecting… Your move was not sent.';
        el.style.display = 'block';
        clearTimeout(el._hideTimer);
    }
}

/* -----------------------------
   GAME ACTIONS
----------------------------- */

async function startTurn() {
    // clear the visual attack pile when a new turn is started
    const pile = document.getElementById("attack-pile");
    if (pile) pile.innerHTML = '';

    await fetch(`/api/game/${gameId}/start`, { method: "POST" });
    fetchState();
}


async function attack(index) {
    if (!currentState) return;
    if (currentState.phase !== "ATTACK") return;
    // allow whichever local player index matches current attacker
    if (currentState.attacker !== localPlayerIndex) return;
    
    // Prevent duplicate/concurrent requests
    if (isRequestInProgress) {
        console.log("[FRONTEND] Request already in progress, ignoring attack");
        return;
    }
    
    isRequestInProgress = true;

    const cards = getHandCards();
    const cardEl = cards[index];

    const isMultiplayer = !!(getMultiplayerRoomCode() && window.socket);

    // Single-player: optimistic move/remove is fine (the local engine is
    // authoritative). Multiplayer: the server is authoritative, so we must NOT
    // optimistically move/remove the clicked card -- the server may play a
    // different card (e.g. if the turn had already expired) and the subsequent
    // game_update render shows the attacker exactly what the server played.
    if (cardEl && !isMultiplayer) {
        animateCardToAttackPile(cardEl);
        // play attack sound on user attack
        try { playAttackSound(); } catch (e) {}
    }

    try {
        // If we're in a multiplayer session, emit socket action instead of REST
        if (isMultiplayer) {
            if (window.socket && window.socket.connected === false) {
                console.warn("[FRONTEND] Socket disconnected - attack NOT sent");
                if (typeof showSocketReconnectNotice === 'function') showSocketReconnectNotice();
                isRequestInProgress = false;
                return;
            }
            // brief pulse so the user sees their click registered; the
            // authoritative card lands in the pile via the server game_update
            if (cardEl) {
                cardEl.classList.add('playing');
                try { playAttackSound(); } catch (e) {}
            }
            window.socket.emit('game_action', {
                room_code: getMultiplayerRoomCode(),
                action: 'attack',
                data: { index: index }
            });

            focusedCardIndex = null;
            // Small delay before re-enabling; the server game_update drives UI
            setTimeout(() => {
                isRequestInProgress = false;
                if (cardEl) cardEl.classList.remove('playing');
            }, 450);
            return;
        }

        const res = await fetch(`/api/game/${gameId}/attack`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ index })
        });

        focusedCardIndex = null;
        const data = await res.json();
        const ui = data.ui_state;
        console.log("Attack response ui:", ui);
        
        // Check if attack was successful
        if (data.results && data.results.error) {
            console.error("[FRONTEND] Attack failed:", data.results.error);
            setOpponentStatus(`Error: ${data.results.error}`);
        } else {
            if (ui && ui.defence_cards) animateOpponentDefense(ui.defence_cards);
            else if (ui && ui.defender_drawn_card) {
                setOpponentStatus("Opponent drew a card");
                // show ghost animation for opponent drawing
                try { await animateOpponentDrawGhost(); } catch (e) { /* ignore */ }
            }
        }

        if (ui && ui.ui_log) renderComments(ui.ui_log);

        // Delay state refresh until animation finishes
        setTimeout(() => {
            fetchState();
            isRequestInProgress = false;
        }, 450);
    } catch (error) {
        console.error("[FRONTEND] Attack request failed:", error);
        isRequestInProgress = false;
    }
}

//Human input
async function defend(indices) {
    const cards = getHandCards();
    const cardEls = indices.map(i => cards[i]).filter(Boolean);
    console.log("Animating defense cards:", cardEls);
    console.log("Defend indices:", indices);
    const payload = { card_indices: indices };
    // If multiplayer, emit over socket
    if (getMultiplayerRoomCode() && window.socket) {
        window.socket.emit('game_action', {
            room_code: getMultiplayerRoomCode(),
            action: 'defend',
            data: payload
        });

        // animate locally, server will send authoritative update
        return;
    }

    const res = await fetch(`/api/game/${gameId}/defend`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
    });

    const data = await res.json();
    console.log("Defend response data:", data);
    // If backend returned used_cards (defense success), animate them
    if (data.used_cards) {
        animateUserDefense(data.used_cards);
    }

    // Render any ui log included in the response
    if (data.ui_log) renderComments(data.ui_log);

    // Refresh authoritative state after a short delay to allow animations
    setTimeout(fetchState, 500);
}


async function drawCard() {
    // remove any visual pile immediately when player chooses to draw
    const pile = document.getElementById('attack-pile');
    if (pile) pile.innerHTML = '';
    hideAttackConfirmModal();

    // If multiplayer, emit draw action
    if (getMultiplayerRoomCode() && window.socket) {
        window.socket.emit('game_action', {
            room_code: getMultiplayerRoomCode(),
            action: 'draw',
            data: {}
        });
        try { await animateDrawGhost(); } catch (e) { /* ignore */ }
        return;
    }

    const res = await fetch(`/api/game/${gameId}/draw`, { method: "POST" });
    const data = await res.json();
    if (data && data.ui_log) renderComments(data.ui_log);
    // show a small draw animation (ghost flying from draw button to our hand)
    try { await animateDrawGhost(); } catch (e) { /* ignore */ }
    // Give backend AI a short moment to act, then refresh state so opponent attack appears
    setTimeout(() => {
        fetchState();
    }, 900);
}

// Animate a ghost card flying from the draw button into the player's hand area
function animateDrawGhost() {
    return new Promise((resolve) => {
        const btn = document.getElementById('draw-button');
        const hand = document.getElementById('player-cards');
        if (!btn || !hand) return resolve();

        const startRect = btn.getBoundingClientRect();
        const targetRect = hand.getBoundingClientRect();

        // create a neutral ghost card (back side or placeholder)
        const ghost = document.createElement('div');
        ghost.className = 'card ghost entering';
        ghost.innerHTML = `\n            <div class="rank">?</div>\n            <div class="center">♦</div>\n            <div class="suit">?</div>\n        `;
        document.body.appendChild(ghost);

        const startX = startRect.left + (startRect.width / 2) - 60;
        const startY = startRect.top + (startRect.height / 2) - 85;
        ghost.style.left = startX + 'px';
        ghost.style.top = startY + 'px';

        requestAnimationFrame(() => {
            ghost.classList.add('visible');
            ghost.classList.remove('entering');
        });

        const targetX = targetRect.left + (targetRect.width / 2) - 60;
        const targetY = targetRect.top + (targetRect.height / 2) - 85;

        requestAnimationFrame(() => {
            const dx = targetX - startX;
            const dy = targetY - startY;
            ghost.style.transform = `translate(${dx}px, ${dy}px) scale(0.98)`;
        });

        const cleanup = () => {
            ghost.removeEventListener('transitionend', cleanup);
            ghost.classList.add('fade-out');
            setTimeout(() => { try { ghost.remove(); } catch (e) {} resolve(); }, 240);
        };

        ghost.addEventListener('transitionend', cleanup);
        setTimeout(() => { if (document.body.contains(ghost)) { cleanup(); } }, 1000);
    });
}

// Animate a ghost card flying from bottom-right (opponent deck) to center-top (attack pile)
function animateOpponentDrawGhost() {
    return new Promise((resolve) => {
        const pile = document.getElementById('attack-pile');
        if (!pile) return resolve();

        const pileRect = pile.getBoundingClientRect();
        const startX = window.innerWidth - 120;
        const startY = window.innerHeight - 200;

        const ghost = document.createElement('div');
        ghost.className = 'card ghost entering';
        ghost.innerHTML = `
            <div class="rank">?</div>
            <div class="center">♣</div>
            <div class="suit">?</div>
        `;
        document.body.appendChild(ghost);

        ghost.style.left = startX + 'px';
        ghost.style.top = startY + 'px';

        requestAnimationFrame(() => {
            ghost.classList.add('visible');
            ghost.classList.remove('entering');
        });

        // Target: top center of screen (where opponent would be)
        const targetX = (window.innerWidth / 2) - 60;
        const targetY = -200; // offscreen top

        requestAnimationFrame(() => {
            const dx = targetX - startX;
            const dy = targetY - startY;
            ghost.style.transform = `translate(${dx}px, ${dy}px) scale(0.92)`;
        });

        const cleanup = () => {
            ghost.removeEventListener('transitionend', cleanup);
            ghost.classList.add('fade-out');
            setTimeout(() => { try { ghost.remove(); } catch (e) {} resolve(); }, 240);
        };

        ghost.addEventListener('transitionend', cleanup);
        setTimeout(() => { if (document.body.contains(ghost)) { cleanup(); } }, 1000);
    });
}

let trailRequestPending = false;

function updateTrailControls(state) {
    const panel = document.getElementById('trail-controls');
    if (!panel) return;
    panel.hidden = state?.phase !== 'RULE_8';
    if (panel.hidden) {
        if (state?.trail_card && (state.phase === 'CLAIM' || state.phase === 'GAME_OVER')) {
            renderTrailPileFromServer(state.trail_card, state.attacker === localPlayerIndex);
            return;
        }
        const pile = document.getElementById('attack-pile');
        pile?.querySelectorAll('.pile-trail').forEach(el => el.remove());
        if (pile) delete pile.dataset.trailCard;
        return;
    }

    const isMyTurn = state.turn_actor === localPlayerIndex;
    const value = state.trail_value;
    const responding = value != null;
    renderTrailPileFromServer(state.trail_card, state.attacker === localPlayerIndex);
    const rank = value === 1 ? 'A' : String(value);
    const hand = state.players?.[localPlayerIndex]?.hand ?? state.hands?.[localPlayerIndex] ?? [];
    const ranks = new Set(hand.map(card => card.slice(0, -1)));
    const canCrash = isMyTurn && responding && ranks.has(rank);
    panel.querySelector('#trail-status').textContent = responding
        ? (isMyTurn ? `Trail card: ${rank}. ${canCrash ? 'Crash with a matching card or let it pass.' : 'Let it pass to continue.'}`
            : `Waiting for your opponent to respond to ${rank}.`)
        : (isMyTurn ? 'Drop an Ace, 2 or 3 to trail.' : 'Waiting for your opponent to drop a Trail card.');

    for (const button of panel.querySelectorAll('[data-trail-drop]')) {
        const dropRank = button.dataset.trailDrop === '1' ? 'A' : button.dataset.trailDrop;
        button.hidden = !isMyTurn || responding || !ranks.has(dropRank);
        button.disabled = trailRequestPending;
    }
    const crash = panel.querySelector('#trail-crash');
    const pass = panel.querySelector('#trail-pass');
    crash.hidden = !canCrash;
    pass.hidden = !isMyTurn || !responding;
    crash.disabled = pass.disabled = trailRequestPending;
}

async function submitTrailAction(action, data) {
    if (trailRequestPending || currentState?.phase !== 'RULE_8'
        || currentState.turn_actor !== localPlayerIndex) return;
    const error = document.getElementById('trail-error');
    error.hidden = true;
    trailRequestPending = true;
    updateTrailControls(currentState);
    try {
        const roomCode = getMultiplayerRoomCode();
        if (roomCode) {
            if (!window.socket?.connected) throw new Error('Connection lost. Reconnect to play your Trail turn.');
            const result = await new Promise((resolve, reject) => {
                window.socket.timeout(10000).emit('game_action', {
                    room_code: roomCode, action, data,
                    idempotency_key: window.crypto?.randomUUID?.()
                }, (timeout, response) => timeout
                    ? reject(new Error('The game server did not confirm the move. Check your connection.'))
                    : resolve(response));
            });
            if (result?.error) throw new Error(result.error);
        } else {
            const path = action === 'rule8_drop' ? 'drop' : 'crash';
            const res = await fetch(`/api/game/${gameId}/rule8/${path}`, {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(data)
            });
            const result = await res.json();
            if (!res.ok || result.error) throw new Error(result.error || 'Trail move failed.');
            if (result.ui_log) renderComments(result.ui_log);
            await fetchState();
        }
    } catch (failure) {
        error.textContent = failure.message;
        error.hidden = false;
    } finally {
        trailRequestPending = false;
        updateTrailControls(currentState);
    }
}

document.getElementById('trail-actions')?.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button || button.disabled || button.hidden) return;
    if (button.dataset.trailDrop) {
        submitTrailAction('rule8_drop', { value: Number(button.dataset.trailDrop) });
    } else {
        submitTrailAction('rule8_crash', { crash: button.id === 'trail-crash' });
    }
});


function animateUserDefense(values) {
    // Create ghost cards animating from bottom (user's hand) to attack pile
    const pile = document.getElementById("attack-pile");
    const zone = document.getElementById("attack-zone");
    if (!pile) return;
    const pileRect = pile.getBoundingClientRect();

    // normalize values so we have objects with {rank, suit}
    const cards = values.map(v => parseCardString(v));

    // Create flying ghost cards from bottom (user's position)
    cards.forEach((card, i) => {
        const ghost = document.createElement("div");
        ghost.className = "card ghost player-card entering" + blackSuitClass(card.suit);
        ghost.innerHTML = `
            <div class="rank">${card.rank}</div>
            <div class="center">${card.suit}</div>
            <div class="suit">${card.suit}</div>
        `;

        document.body.appendChild(ghost);
        ghost.style.position = "fixed";
        ghost.style.left = "50%";
        ghost.style.bottom = "-200px";
        ghost.style.transform = "translateX(-50%) scale(0.6)";
        ghost.style.zIndex = 1000;
        ghost.style.opacity = "0";

        const offsetX = i === 0 ? -12 : 12;
        const rotate = i === 0 ? -6 : 6;

        // Animate from bottom to pile
        setTimeout(() => {
            ghost.classList.remove('entering');
            ghost.classList.add('visible');
            ghost.style.transition = "all 0.6s cubic-bezier(0.34, 1.56, 0.64, 1)";
            ghost.style.left = (pileRect.left + pileRect.width/2 + offsetX) + "px";
            ghost.style.top = (pileRect.top + pileRect.height/2) + "px";
            ghost.style.bottom = "auto";
            ghost.style.transform = `translate(-50%, -50%) rotate(${rotate}deg) scale(0.9)`;
            ghost.style.opacity = "1";
        }, i * 100);

        // Flash attack zone when cards land
        setTimeout(() => {
            if (zone) {
                zone.classList.add('flash');
                setTimeout(() => zone.classList.remove('flash'), 600);
            }
        }, 600 + (i * 100));

        // Fade out
        setTimeout(() => {
            ghost.classList.add('fade-out');
            setTimeout(() => ghost.remove(), 400);
        }, 1500 + (i * 100));
    });

    // Also add static cards to pile for persistence
    const maxCardsAcross = 3;
    const cardMargin = 6;
    const cardWidth = Math.max(40, Math.floor((pileRect.width - (cardMargin * (maxCardsAcross + 1))) / maxCardsAcross));
    const cardHeight = Math.max(56, Math.floor(pileRect.height - 8));

    // Remove any previous defense visuals to avoid duplication on repeated updates
    try {
        const prevDefense = pile.querySelectorAll('.pile-defense');
        prevDefense.forEach(el => el.remove());
    } catch (e) { /* non-fatal */ }

    cards.forEach((card, i) => {
        const el = document.createElement('div');
        el.className = 'card pile-defense player-card entering' + blackSuitClass(card.suit);
        el.innerHTML = `
            <div class="rank">${card.rank}</div>
            <div class="center">${card.suit}</div>
            <div class="suit">${card.suit}</div>
        `;
        el.style.width = cardWidth + 20 + 'px';
        el.style.height = cardHeight + 'px';
        el.style.display = 'inline-block';
        el.style.margin = cardMargin + 'px';
        el.style.verticalAlign = 'top';

        pile.appendChild(el);
        requestAnimationFrame(() => el.classList.remove('entering'));
    });

    setOpponentStatus("You defended with cards: " + cards.map(v => v.rank + v.suit).join(", "));
}

function animateOpponentDefense(values) {
    // Create ghost cards animating from top to attack pile
    const pile = document.getElementById("attack-pile");
    const zone = document.getElementById("attack-zone");
    if (!pile) return;
    const pileRect = pile.getBoundingClientRect();

    // normalize values so we have objects with {rank, suit}
    const cards = values.map(v => parseCardString(v));

    // Create flying ghost cards from top
    cards.forEach((card, i) => {
        const ghost = document.createElement("div");
        ghost.className = "card ghost opponent-card entering" + blackSuitClass(card.suit);
        ghost.innerHTML = `
            <div class="rank">${card.rank}</div>
            <div class="center">${card.suit}</div>
            <div class="suit">${card.suit}</div>
        `;

        document.body.appendChild(ghost);
        ghost.style.position = "fixed";
        ghost.style.left = "50%";
        ghost.style.top = "-200px";
        ghost.style.transform = "translateX(-50%) scale(0.6)";
        ghost.style.zIndex = 1000;
        ghost.style.opacity = "0";

        const offsetX = i === 0 ? -12 : 12;
        const rotate = i === 0 ? -6 : 6;

        // Animate from top to pile
        setTimeout(() => {
            ghost.classList.remove('entering');
            ghost.classList.add('visible');
            ghost.style.transition = "all 0.6s cubic-bezier(0.34, 1.56, 0.64, 1)";
            ghost.style.left = (pileRect.left + pileRect.width/2 + offsetX) + "px";
            ghost.style.top = (pileRect.top + pileRect.height/2) + "px";
            ghost.style.transform = `translate(-50%, -50%) rotate(${rotate}deg) scale(0.9)`;
            ghost.style.opacity = "1";
        }, i * 100);

        // Flash attack zone when cards land
        setTimeout(() => {
            if (zone) {
                zone.classList.add('flash');
                setTimeout(() => zone.classList.remove('flash'), 600);
            }
        }, 600 + (i * 100));

        // Fade out
        setTimeout(() => {
            ghost.classList.add('fade-out');
            setTimeout(() => ghost.remove(), 400);
        }, 1500 + (i * 100));
    });

    // Also add static cards to pile for persistence
    const maxCardsAcross = 3;
    const cardMargin = 6;
    const cardWidth = Math.max(40, Math.floor((pileRect.width - (cardMargin * (maxCardsAcross + 1))) / maxCardsAcross));
    const cardHeight = Math.max(56, Math.floor(pileRect.height - 8));

    // Remove any previous defense visuals to avoid duplication on repeated updates
    try {
        const prevDefense = pile.querySelectorAll('.pile-defense');
        prevDefense.forEach(el => el.remove());
    } catch (e) { /* non-fatal */ }

    cards.forEach((card, i) => {
        const el = document.createElement('div');
        el.className = 'card pile-defense opponent-card entering' + blackSuitClass(card.suit);
        el.innerHTML = `
            <div class="rank">${card.rank}</div>
            <div class="center">${card.suit}</div>
            <div class="suit">${card.suit}</div>
        `;
        el.style.width = cardWidth + 20 + 'px';
        el.style.height = cardHeight + 'px';
        el.style.display = 'inline-block';
        el.style.margin = cardMargin + 'px';
        el.style.verticalAlign = 'top';

        pile.appendChild(el);
        requestAnimationFrame(() => el.classList.remove('entering'));
    });

    setOpponentStatus("Opponent defended, with cards: " + cards.map(v => v.rank + v.suit).join(", "));
}

function setOpponentStatus(text) {
    const agentText = document.getElementById("agent-text");
    if (window.hybridPanel) {
        window.hybridPanel.setMessage('status', text);
    } else if (agentText) {
        agentText.textContent = text;
    }
}
/* -----------------------------
   RENDERING (TEMP / DEBUG)
----------------------------- */

async function renderState(state) {
    updateTrailControls(state);
    // document.getElementById("state").innerText =
    //     JSON.stringify(state, null, 2);
    let myHand = null;

    // First priority: if server provided masked `players` array with full `hand` for this client,
    // use it (this is how multiplayer sends per-player masked hands).
    if (state && Array.isArray(state.players) && state.players[localPlayerIndex] && Array.isArray(state.players[localPlayerIndex].hand)) {
        myHand = state.players[localPlayerIndex].hand;
    } else {
        // Prefer authoritative player details from server API as before
        const playerDetails = await fetchPlayerDetails();
        if (playerDetails && Array.isArray(playerDetails.hand)) {
            myHand = playerDetails.hand;
        } else {
            // Try to find our index in state.players by name (legacy)
            if (myPlayer && myPlayer.name && Array.isArray(state.players)) {
                const idx = state.players.findIndex(p => p.name === myPlayer.name);
                if (idx >= 0 && state.hands && state.hands[idx]) {
                    myHand = state.hands[idx];
                }
            }
            // Fallback: use hands mapping if available, else empty array
            if (!myHand) myHand = (state.hands && state.hands[localPlayerIndex]) || [];
        }
    }

    renderCards(myHand, state?.penalty_locked_indices || []);
    updateAttackZone();
    // update tracking badge based on phase and whether it's our turn
    if (state) {
        const phase = state.phase || '';
        // determine if local player is attacker or defender
        const isLocalAttacker = state.attacker === localPlayerIndex;
        const isLocalDefender = state.defender === localPlayerIndex;

        if (phase === 'ATTACK' && isLocalAttacker) {
            setTrackingBadge('Attack', 'attack');
            updateHandHighlight('attack');
        } else if (phase === 'DEFENSE' && isLocalDefender) {
            setTrackingBadge('Defend or Draw', 'defend');
            // If the user can defend or draw, show draw steady glow to suggest drawing is available
            updateHandHighlight('draw');
        } else if (phase === 'RULE_8') {
            lowerRaisedCard();
            clearDefenseSelections();
            hideDefendButton();
            hideAttackConfirmModal();
            setTrackingBadge('Rule 8', 'info');
            updateHandHighlight('none');
        } else if (phase === 'GAME_OVER') {
            setTrackingBadge('Game Over', 'info');
            updateHandHighlight('none');
            // Fetch fresh state before showing modal to ensure win type is correct
            console.log("[FRONTEND] Game over detected, fetching final state before modal");
            // await fetchState();
            showGameModal();
            console.log("Game Over");
        } else {
            // opponent's turn or waiting: hide badge or show neutral
            setTrackingBadge('Waiting...', 'info');
            updateHandHighlight('none');
        }
        // If opponent has played an attack card and we're the defender
        if (state.attack_card && state.attacker !== localPlayerIndex && state.defender === localPlayerIndex) {
            if (state.attack_card !== lastDisplayedAttack) {
                // In multiplayer: proceed automatically (no confirm modal)
                if (getMultiplayerRoomCode()) {
                    hideAttackConfirmModal();
                    try {
                        await animateOpponentGhost(state.attack_card);
                        try { playAttackSound(); } catch (e) {}
                        appendOpponentAttack(state.attack_card);
                        lastDisplayedAttack = state.attack_card;
                    } catch (e) {
                        // Fallback: append without animation
                        appendOpponentAttack(state.attack_card);
                        lastDisplayedAttack = state.attack_card;
                    }
                } else {
                    // Single-player: require user confirmation so they can follow AI
                    pendingOpponentAttack = state.attack_card;
                    showAttackConfirmModal();
                }
            }
        }
        // If the LOCAL player attacked, re-render the pile from the server's
        // authoritative attack_card. This guarantees the attacker sees exactly
        // the card the server played (they can differ when the turn had already
        // expired server-side). Without this, the attacker is left looking at
        // whatever the optimistic click animation placed in the pile, even when
        // the engine played something else.
        if (state.attack_card && state.attacker === localPlayerIndex && state.attack_card !== lastDisplayedAttack) {
            try {
                renderAttackerPileFromServer(state.attack_card);
                lastDisplayedAttack = state.attack_card;
            } catch (e) {
                console.warn('[FRONTEND] Failed to render attacker pile from server state', e);
            }
        }
        // Update draw button visibility/state
        updateDrawButton(state);
    }
}

function showGameModal(){
    window.advancedGameUI?.clearClaimDisplay();
    if (window.officialRulingPendingClose) return;
    if (window.pendingOfficialRuling && window.gameOfficial) {
        const ruling = window.pendingOfficialRuling;
        window.pendingOfficialRuling = null;
        window.officialRulingPendingClose = true;
        const penalties = (ruling.penalties || []).map((item) => `${item.player}: ${item.reason} ${item.ruling}`).join(' ');
        window.gameOfficial.show({
            title: ruling.title,
            message: ruling.message,
            penalty: penalties,
            onClose: () => { window.officialRulingPendingClose = false; showGameModal(); },
        });
        return;
    }
    console.log("[FRONTEND] showGameModal() called");
    if (!currentState) {
        console.log("[FRONTEND] No currentState, aborting modal");
        return;
    }
    
    var gameOverCont = document.querySelector('.game-over-modal-cont');
    var gameOverModal = document.querySelector(".game-over-modal");
    
    if (!gameOverCont || !gameOverModal) {
        console.error("[FRONTEND] Modal elements not found!");
        return;
    }
    
    console.log("[FRONTEND] Modal elements found, populating data...");
    console.log("[FRONTEND] Current state:", currentState);
    console.log("[FRONTEND] UI log:", currentState?.ui_log);
    console.log("[FRONTEND] Game over flag:", currentState?.game_over);
    console.log("[FRONTEND] Winner:", currentState?.winner);
    
    // Populate winner information
    const winnerId = currentState.winner;
    const isPlayerWinner = winnerId === localPlayerIndex;
    const winnerBadge = document.getElementById('winner-badge');
    const winType = document.getElementById('win-type');
    
    if (winnerBadge) {
        winnerBadge.textContent = isPlayerWinner ? 'You Win!' : 'Opponent Wins!';
        winnerBadge.className = isPlayerWinner ? 'winner-badge player-win' : 'winner-badge opponent-win';
    }
    
    // Extract win type from UI log (last message usually contains win type)
    if (winType) {
        if (currentState.win_type === 'trail') {
            winType.textContent = 'Trail Win';
            winType.className = 'win-type trail-win';
        } else if (currentState.ui_log && Array.isArray(currentState.ui_log) && currentState.ui_log.length > 0) {
        const lastLog = currentState.ui_log[currentState.ui_log.length - 1];
        console.log("[FRONTEND] Last UI log message:", lastLog);
        console.log("[FRONTEND] Full UI log:", currentState.ui_log);
        
        // Check in specific order - most specific first
        if (lastLog.includes('CRAZY ESCAPE WIN')) {
            console.log("[FRONTEND] Detected CRAZY ESCAPE WIN");
            winType.textContent = '🤣CRAZY ESCAPE WIN';
            winType.className = 'win-type crazy-win';
        } else if (lastLog.includes('TRAIL WIN')) {
            console.log("[FRONTEND] Detected TRAIL WIN");
            winType.textContent = '👌TRAIL WIN';
            winType.className = 'win-type trail-win';
        } else if (lastLog.includes('ESCAPE WIN')) {
            console.log("[FRONTEND] Detected ESCAPE WIN");
            winType.textContent = '😉ESCAPE WIN';
            winType.className = 'win-type escape-win';
        } else if (lastLog.includes('DEALUXE WIN')) {
            console.log("[FRONTEND] Detected DEALUXE WIN");
            winType.textContent = '😍DEALUXE WIN';
            winType.className = 'win-type dealuxe-win';
        } else {
            console.log("[FRONTEND] No win type detected, using default");
            winType.textContent = 'Victory';
            winType.className = 'win-type';
        }
        } else {
            console.log("[FRONTEND] No UI log available to determine win type");
            winType.textContent = 'Victory';
            winType.className = 'win-type';
        }
    }
    
    renderFinalScores(currentState);
    renderWinnerHand(currentState);
    
    // Display winnings and balance if player won
    // In multiplayer, the server awards winnings; skip client-side session completion
    // and just show prize pool if available.
    try {
        if (getMultiplayerRoomCode()) {
            const prizeDisplay = document.getElementById('prize-display');
            const winningsAmount = document.getElementById('winnings-amount');
            if (isPlayerWinner && prizeDisplay) {
                prizeDisplay.style.display = 'block';
                if (winningsAmount) {
                    const prizePool = parseFloat(sessionStorage.getItem('prize_pool')) || 0;
                    winningsAmount.textContent = window.formatGameAmount(prizePool);
                }
            }
        } else {
            // single-player: complete session and fetch updated balance
            displayGameOverFinancials(isPlayerWinner);
        }
    } catch (e) { /* non-fatal */ }

    // Tournament-mode override: replace balance/prize display with bracket CTAs
    try {
        if (window.tournamentInfo && window.tournamentInfo.is_tournament) {
            applyTournamentModal(window.tournamentInfo, isPlayerWinner);
        }
    } catch (e) { console.warn('[FRONTEND] applyTournamentModal failed', e); }

    // Play game over sound
    playGameOverSound(isPlayerWinner);
    
    console.log("[FRONTEND] Showing modal by adding 'show-game-over' class...");
    gameOverCont.classList.add("show-game-over");
    gameOverModal.classList.add("show-game-over");
    console.log("[FRONTEND] Modal should now be visible");
}

function getFinalHandCount(state, playerIndex) {
    const player = state && Array.isArray(state.players) ? state.players[playerIndex] : null;
    if (player) {
        if (Array.isArray(player.hand)) return player.hand.length;
        if (Number.isFinite(Number(player.hand_count))) return Number(player.hand_count);
    }
    const hand = state && state.hands
        ? (state.hands[playerIndex] || state.hands[String(playerIndex)])
        : null;
    return Array.isArray(hand) ? hand.length : 0;
}

function percentageScore(maximum, remaining) {
    const max = Math.max(1, Number(maximum) || 1);
    return Math.max(0, Math.min(100, Math.round(((max - remaining) / max) * 100)));
}

function renderFinalScores(state) {
    const opponentIndex = localPlayerIndex === 0 ? 1 : 0;
    const myRemaining = getFinalHandCount(state, localPlayerIndex);
    const opponentRemaining = getFinalHandCount(state, opponentIndex);
    let myMaximum;
    let opponentMaximum;

    if (getMultiplayerRoomCode() && window.currentMultiplayerProgress) {
        myMaximum = Math.max(window.currentMultiplayerProgress.meMax || 0, myRemaining);
        opponentMaximum = Math.max(window.currentMultiplayerProgress.oppMax || 0, opponentRemaining);
        window.currentMultiplayerProgress.meMax = myMaximum;
        window.currentMultiplayerProgress.oppMax = opponentMaximum;
    } else {
        const fallback = parseInt(sessionStorage.getItem('card_count'), 10) || 1;
        myMaximum = Math.max(playerMaxSeen[String(localPlayerIndex)] || fallback, myRemaining);
        opponentMaximum = Math.max(playerMaxSeen[String(opponentIndex)] || fallback, opponentRemaining);
    }

    const playerScore = document.getElementById('player-final-score');
    const opponentScore = document.getElementById('opponent-final-score');
    if (playerScore) playerScore.textContent = String(percentageScore(myMaximum, myRemaining));
    if (opponentScore) opponentScore.textContent = String(percentageScore(opponentMaximum, opponentRemaining));
}

function getWinnerHand(state) {
    if (state && Array.isArray(state.winner_hand)) return state.winner_hand;
    if (!state || state.winner == null || !state.hands) return [];
    return state.hands[state.winner] || state.hands[String(state.winner)] || [];
}

function renderWinnerHand(state) {
    const summary = document.getElementById('winner-hand-summary');
    const ranks = document.getElementById('winner-hand-ranks');
    if (!summary || !ranks) return;

    const winnerHand = getWinnerHand(state);
    ranks.replaceChildren();
    winnerHand.forEach(value => {
        const card = parseCardString(value);
        const rank = document.createElement('span');
        rank.className = 'winner-card-rank';
        rank.textContent = card.rank;
        rank.setAttribute('aria-label', `Card ${card.rank}`);
        ranks.appendChild(rank);
    });
    summary.hidden = winnerHand.length === 0;
}

/**
 * Apply tournament-specific result UI to the game-over modal.
 * Hides fake-balance / prize-pool rows and shows bracket-redirect CTAs
 * tailored to winner vs loser, and round type (Semi-Final, Final, Third-Place).
 *
 * @param {Object} info  - tournament_info from game_over socket payload
 * @param {boolean} isWinner - whether the local player won
 */
function applyTournamentModal(info, isWinner) {
    // Hide standard financial elements — tournament mode uses real-credit flow server-side
    const balanceSummary = document.getElementById('balance-summary');
    const prizeDisplay = document.getElementById('prize-display');
    const newGameBtn = document.getElementById('game-over-new-game-btn');
    if (balanceSummary) balanceSummary.style.display = 'none';
    if (prizeDisplay) prizeDisplay.style.display = 'none';
    if (newGameBtn) newGameBtn.style.display = 'none';

    // Show the tournament-specific section
    const section = document.getElementById('tournament-result-section');
    if (!section) return;
    section.style.display = 'block';

    const bracketUrl = info.bracket_url || '/tournaments';

    if (isWinner) {
        // --- Winner path ---
        const winnerActions = document.getElementById('tournament-winner-actions');
        if (!winnerActions) return;
        winnerActions.style.display = 'flex';

        // Contextual winner message
        const winnerMsg = document.getElementById('tournament-winner-msg');
        if (winnerMsg) {
            if (info.round_name === 'Final') {
                winnerMsg.textContent = '🥇 Champion! You won the tournament!';
            } else if (info.round_name === 'Third-Place') {
                winnerMsg.textContent = '🥉 Third Place! Well played!';
            } else if (info.next_round_name) {
                winnerMsg.textContent = `🏆 You're through to the ${info.next_round_name}!`;
            } else {
                winnerMsg.textContent = '🏆 You advanced! Check the bracket for your next match.';
            }
        }

        // View Bracket button
        const btnBracket = document.getElementById('btn-view-bracket');
        if (btnBracket) btnBracket.href = bracketUrl;

        // Next Fixture button — only shown when there's a named next round
        if (info.next_round_name) {
            const btnNext = document.getElementById('btn-next-fixture');
            const nextLabel = document.getElementById('next-fixture-label');
            if (btnNext) {
                btnNext.href = bracketUrl;
                btnNext.style.display = 'inline-flex';
            }
            if (nextLabel) nextLabel.textContent = `${info.next_round_name} →`;
        }

    } else {
        // --- Loser path ---
        const loserActions = document.getElementById('tournament-loser-actions');
        if (!loserActions) return;
        loserActions.style.display = 'flex';

        // Contextual loser message
        const loserMsg = document.getElementById('tournament-loser-msg');
        if (loserMsg) {
            if (info.round_name === 'Semi-Final') {
                loserMsg.textContent = '💪 You\'re not done yet — you\'re in the 3rd-Place Playoff!';
            } else if (info.round_name === 'Final') {
                loserMsg.textContent = '🥈 Runner-up! Great run in the tournament.';
            } else if (info.round_name === 'Third-Place') {
                loserMsg.textContent = '4th place — great effort! Try again in the next tournament.';
            } else {
                loserMsg.textContent = 'You\'ve been eliminated. Better luck next time!';
            }
        }

        // "Go to Playoffs" — shown only for semi-final losers
        if (info.round_name === 'Semi-Final' && info.third_place_url) {
            const btnPlayoffs = document.getElementById('btn-go-playoffs');
            if (btnPlayoffs) {
                btnPlayoffs.href = info.third_place_url;
                btnPlayoffs.style.display = 'inline-flex';
            }
        }

        // View Bracket button for loser
        const btnBracketLoser = document.getElementById('btn-view-bracket-loser');
        if (btnBracketLoser) btnBracketLoser.href = bracketUrl;
    }

    console.log('[FRONTEND] Tournament modal applied:', info.round_name, isWinner ? 'winner' : 'loser');
}

// Toggle hand glow based on current user action
function updateHandHighlight(mode){
    const hand = document.getElementById('player-cards');
    if (!hand) return;
    hand.classList.remove('hand-attack','hand-draw');
    if (mode === 'attack') hand.classList.add('hand-attack');
    else if (mode === 'draw') hand.classList.add('hand-draw');
}

// Display winnings and balance in game over modal
async function displayGameOverFinancials(isPlayerWinner) {
    const prizeDisplay = document.getElementById('prize-display');
    const winningsAmount = document.getElementById('winnings-amount');
    const finalBalance = document.getElementById('final-balance');
    
    // Get session data from sessionStorage
    const gameId = sessionStorage.getItem('game_id');
    const prizePool = parseFloat(sessionStorage.getItem('prize_pool')) || 0;
    
    console.log('[GAME-OVER] displayGameOverFinancials called');
    console.log('[GAME-OVER] isPlayerWinner:', isPlayerWinner);
    console.log('[GAME-OVER] prizePool:', prizePool);
    console.log('[GAME-OVER] gameId:', gameId);
    
    // Show prize if player won
    if (isPlayerWinner && prizeDisplay) {
        prizeDisplay.style.display = 'block';
        if (winningsAmount) {
            winningsAmount.textContent = window.formatGameAmount(prizePool);
            console.log('[GAME-OVER] Displayed winnings:', prizePool.toFixed(2));
        }
    }
    
    // Complete session and get updated balance from backend
    if (gameId) {
        try {
            const winnerId = isPlayerWinner ? localPlayerIndex : (localPlayerIndex === 0 ? 1 : 0);
            console.log('[GAME-OVER] Calling session/complete with winnerId:', winnerId);
            
            const response = await fetch('/api/session/complete', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    game_id: gameId,
                    winner_id: winnerId === 0 ? 'player' : 'ai'
                })
            });
            
            const data = await response.json();
            console.log('[GAME-OVER] Session complete response:', data);
            
            // TRUST THE BACKEND - use the balance it returns
            if (data.success && data.new_balance && finalBalance) {
                const backendBalance = typeof data.new_balance === 'object'
                    ? (window.gameBalanceType === 'fake' ? data.new_balance.fake : data.new_balance.real)
                    : data.new_balance;
                finalBalance.textContent = window.formatGameAmount(backendBalance);
                console.log('[GAME-OVER] Final balance from backend:', backendBalance.toFixed(2));
            } else if (finalBalance) {
                // Fallback if no balance in response
                finalBalance.textContent = 'Unable to fetch updated balance';
                console.error('[GAME-OVER] No new_balance in response');
            }
        } catch (error) {
            console.error('[GAME-OVER] Error completing session:', error);
            if (finalBalance) {
                finalBalance.textContent = 'Error fetching balance';
            }
        }
    } else {
        console.warn('[GAME-OVER] No gameId found in sessionStorage');
    }
}

function parseCardString(s) {
    if (!s) return { rank: s, suit: '' };
    const str = String(s).replace(/\s*icon$/i, '').trim();
    // Unicode suit symbols used by the engine, e.g. "K" + spade.
    const m = str.match(/^([0-9]{1,2}|[AJQK])([\u2665\u2666\u2663\u2660])$/);
    if (m) return { rank: m[1], suit: m[2] };
    // Legacy letter suits ("KH", "10Hearts").
    const m2 = str.match(/^([0-9]{1,2}|[AJQK])([a-zA-Z]+)$/i);
    if (m2) return { rank: m2[1], suit: m2[2] };
    const alt = str.match(/^(.+?)([a-zA-Z]+)$/);
    if (alt) return { rank: alt[1], suit: alt[2] };
    return { rank: str, suit: '' };
}

// Real-deck coloring helper: returns ' black-suit' for clubs & spades (black ink).
function blackSuitClass(suit) {
    return (suit === "♠" || suit === "♣") ? " black-suit" : "";
}

// Render the attacker's own pile card from authoritative server state.
// Unlike animateCardToAttackPile (optimistic; removes the clicked card from
// the hand), this builds the pile card from the value the SERVER actually
// played, so the attacker is never left looking at a different card than the
// engine played (e.g. after a turn-expiry auto-play).
function renderAttackerPileFromServer(value) {
    const pile = document.getElementById('attack-pile');
    if (!pile || !value) return;
    pile.querySelectorAll('.pile-attack').forEach(el => el.remove());
    pile.querySelectorAll('.pile-defense').forEach(el => el.remove());

    const pileRect = pile.getBoundingClientRect();
    const card = parseCardString(value);
    const maxCardsAcross = 3;
    const cardMargin = 6;
    const cardWidth = Math.max(40, Math.floor((pileRect.width - (cardMargin * (maxCardsAcross + 1))) / maxCardsAcross));
    const cardHeight = Math.max(56, Math.floor(pileRect.height - 8));

    const el = document.createElement('div');
    let cls = 'card pile-attack player-card entering';
    const cardBg = playerCardBgClass(card.rank);
    if (cardBg) cls += ' player-card-' + cardBg + '-bg';
    el.className = cls + blackSuitClass(card.suit);
    el.innerHTML = `
            <div class="rank">${card.rank}</div>
            <div class="center">${card.suit}</div>
            <div class="suit">${card.suit}</div>
        `;
    el.style.width = cardWidth + 'px';
    el.style.height = cardHeight + 'px';
    el.style.display = 'inline-block';
    el.style.margin = cardMargin + 'px';
    el.style.verticalAlign = 'top';
    pile.appendChild(el);
    requestAnimationFrame(() => el.classList.remove('entering'));
}

// The engine removes a Trail card from the hand before this update arrives.
// Rebuild it from public server state so both players and reconnecting clients
// see the exact card in the shared pile.
function renderTrailPileFromServer(value, isLocalAttacker) {
    const pile = document.getElementById('attack-pile');
    if (!pile || !value) return;
    if (pile.dataset.trailCard === value && pile.querySelector('.pile-trail')) return;
    pile.querySelectorAll('.pile-attack, .pile-defense, .pile-trail').forEach(el => el.remove());

    const pileRect = pile.getBoundingClientRect();
    const card = parseCardString(value);
    const cardMargin = 6;
    const cardWidth = Math.max(40, Math.floor((pileRect.width - (cardMargin * 4)) / 3));
    const cardHeight = Math.max(56, Math.floor(pileRect.height - 8));
    const el = document.createElement('div');
    let cls = `card pile-attack pile-trail ${isLocalAttacker ? 'player-card' : 'opponent-card'} entering`;
    if (isLocalAttacker) {
        const cardBg = playerCardBgClass(card.rank);
        if (cardBg) cls += ' player-card-' + cardBg + '-bg';
    }
    el.className = cls + blackSuitClass(card.suit);
    el.innerHTML = `<div class="rank">${card.rank}</div><div class="center">${card.suit}</div><div class="suit">${card.suit}</div>`;
    el.style.width = cardWidth + 'px';
    el.style.height = cardHeight + 'px';
    el.style.display = 'inline-block';
    el.style.margin = cardMargin + 'px';
    el.style.verticalAlign = 'top';
    pile.dataset.trailCard = value;
    pile.appendChild(el);
    requestAnimationFrame(() => el.classList.remove('entering'));
}

function appendOpponentAttack(value) {
    const pile = document.getElementById('attack-pile');
    if (!pile) return;
    const pileRect = pile.getBoundingClientRect();
    const card = parseCardString(value);
    const maxCardsAcross = 3;
    const cardMargin = 6;
    const cardWidth = Math.max(40, Math.floor((pileRect.width - (cardMargin * (maxCardsAcross + 1))) / maxCardsAcross));
    const cardHeight = Math.max(56, Math.floor(pileRect.height - 8));

    // remove previous visuals
    const prevAttack = pile.querySelectorAll('.pile-attack');
    prevAttack.forEach(el => el.remove());
    const prevDefense = pile.querySelectorAll('.pile-defense');
    prevDefense.forEach(el => el.remove());

    const el = document.createElement('div');
    el.className = 'card pile-attack opponent-card entering' + blackSuitClass(card.suit);
    el.innerHTML = `\n            <div class="rank">${card.rank}</div>\n            <div class="center">${card.suit}</div>\n            <div class="suit">${card.suit}</div>\n        `;
    el.style.width = cardWidth + 'px';
    el.style.height = cardHeight + 'px';
    el.style.display = 'inline-block';
    el.style.margin = cardMargin + 'px';
    el.style.verticalAlign = 'top';
    pile.appendChild(el);
    requestAnimationFrame(() => el.classList.remove('entering'));
    // play attack sound when the attack card lands in pile
    try { playAttackSound(); } catch (e) {}
    lastDisplayedAttack = value;
}

// Animate a transient ghost card flying from top (opponent) into the attack pile.
function animateOpponentGhost(value) {
    return new Promise((resolve) => {
        const pile = document.getElementById('attack-pile');
        if (!pile) return resolve();
        const pileRect = pile.getBoundingClientRect();

        const startX = window.innerWidth / 2; // from top center (opponent)
        const startY = Math.max(24, pileRect.top - 160);

        const card = parseCardString(value);
        const ghost = document.createElement('div');
        ghost.className = 'card ghost opponent-card entering' + blackSuitClass(card.suit);
        ghost.innerHTML = `\n            <div class="rank">${card.rank}</div>\n            <div class="center">${card.suit}</div>\n            <div class="suit">${card.suit}</div>\n        `;
        document.body.appendChild(ghost);

        // place at start
        ghost.style.left = startX - 60 + 'px';
        ghost.style.top = startY + 'px';

        requestAnimationFrame(() => {
            ghost.classList.add('visible');
            ghost.classList.remove('entering');
        });

        // compute target center inside pile
        const targetX = pileRect.left + (pileRect.width / 2) - 60;
        const targetY = pileRect.top + (pileRect.height / 2) - 85;

        // animate via transform
        requestAnimationFrame(() => {
            const dx = targetX - (startX - 60);
            const dy = targetY - startY;
            ghost.style.transform = `translate(${dx}px, ${dy}px) scale(0.92)`;
        });

        // after transition, do a quick fade and remove
        const cleanup = () => {
            ghost.removeEventListener('transitionend', cleanup);
            ghost.classList.add('fade-out');
            setTimeout(() => { try { ghost.remove(); } catch (e) {} resolve(); }, 240);
        };
        ghost.addEventListener('transitionend', cleanup);
        // safety resolve in case transitionend doesn't fire
        setTimeout(() => { if (document.body.contains(ghost)) { cleanup(); } }, 900);
    });
}

function showAttackConfirmModal() {
    // don't recreate if already present
    if (document.getElementById('attack-confirm-modal')) return;
    const pile = document.getElementById('attack-pile');
    const handDiv = document.getElementById('player-cards');
    const modal = document.createElement('div');
    modal.id = 'attack-confirm-modal';
    modal.className = 'attack-confirm-modal';
    modal.innerHTML = `
        
        <div class="attack-confirm-actions gen-flex-col">
            <div class="caption">Allow opponent to play a card</div>
            <button id="attack-confirm-proceed" class="btn"><i class="fa-solid fa-check"></i> Proceed Game</button>
        </div>
    `;
    // position modal over pile
    if (handDiv && handDiv.parentElement) handDiv.appendChild(modal);

    document.getElementById('attack-confirm-proceed').addEventListener('click', async () => {
        hideAttackConfirmModal();
        if (pendingOpponentAttack) {
            // play a ghost animation then append the static pile visual
            await animateOpponentGhost(pendingOpponentAttack);
            // play attack sound on opponent reveal
            try { playAttackSound(); } catch (e) {}
            appendOpponentAttack(pendingOpponentAttack);
            pendingOpponentAttack = null;
        }
    });
    // document.getElementById('attack-confirm-cancel').addEventListener('click', () => {
    //     hideAttackConfirmModal();
    //     // Keep pending until user confirms; optionally clear
    //     pendingOpponentAttack = null;
    // });
}

function hideAttackConfirmModal() {
    const m = document.getElementById('attack-confirm-modal');
    if (m) m.remove();
}

// Play a pleasant bell sound using Web Audio API
function playBellSound() {
    try {
        const audioContext = new (window.AudioContext || window.webkitAudioContext)();
        
        // Create oscillators for a bell-like tone (fundamental + harmonics)
        const now = audioContext.currentTime;
        const duration = 0.6;
        
        // Fundamental frequency (like a gentle chime)
        const osc1 = audioContext.createOscillator();
        osc1.frequency.setValueAtTime(800, now);
        osc1.type = 'sine';
        
        // Second harmonic
        const osc2 = audioContext.createOscillator();
        osc2.frequency.setValueAtTime(1200, now);
        osc2.type = 'sine';
        
        // Create gain nodes for volume control and fade out
        const gain1 = audioContext.createGain();
        gain1.gain.setValueAtTime(0.15, now);
        gain1.gain.exponentialRampToValueAtTime(0.01, now + duration);
        
        const gain2 = audioContext.createGain();
        gain2.gain.setValueAtTime(0.08, now);
        gain2.gain.exponentialRampToValueAtTime(0.01, now + duration);
        
        // Connect the audio graph
        osc1.connect(gain1);
        osc2.connect(gain2);
        gain1.connect(audioContext.destination);
        gain2.connect(audioContext.destination);
        
        // Start and stop
        osc1.start(now);
        osc2.start(now);
        osc1.stop(now + duration);
        osc2.stop(now + duration);
    } catch (e) {
        console.warn('Could not play bell sound:', e);
    }
}

// Short percussive "attack" sound using Web Audio API
function playAttackSound() {
    try {
        const audioContext = new (window.AudioContext || window.webkitAudioContext)();
        const now = audioContext.currentTime;
        const duration = 0.28;

        // Low square wave for punch
        const osc1 = audioContext.createOscillator();
        osc1.type = 'square';
        osc1.frequency.setValueAtTime(220, now);

        const gain1 = audioContext.createGain();
        gain1.gain.setValueAtTime(0.0001, now);
        gain1.gain.exponentialRampToValueAtTime(0.22, now + 0.02);
        gain1.gain.exponentialRampToValueAtTime(0.002, now + duration);

        // Click transient (higher freq triangle)
        const osc2 = audioContext.createOscillator();
        osc2.type = 'triangle';
        osc2.frequency.setValueAtTime(1200, now);

        const gain2 = audioContext.createGain();
        gain2.gain.setValueAtTime(0.0001, now);
        gain2.gain.exponentialRampToValueAtTime(0.12, now + 0.015);
        gain2.gain.exponentialRampToValueAtTime(0.001, now + 0.18);

        osc1.connect(gain1); gain1.connect(audioContext.destination);
        osc2.connect(gain2); gain2.connect(audioContext.destination);

        osc1.start(now); osc2.start(now);
        osc1.stop(now + duration); osc2.stop(now + 0.2);
    } catch (e) {
        console.warn('Could not play attack sound:', e);
    }
}

// Play game over sound (celebratory or sad tone)
function playGameOverSound(isWin) {
    try {
        const audioContext = new (window.AudioContext || window.webkitAudioContext)();
        const now = audioContext.currentTime;
        const duration = 1.2;
        
        if (isWin) {
            // Victory/celebratory sound - ascending tones
            const notes = [523, 659, 784]; // C5, E5, G5
            notes.forEach((freq, idx) => {
                const osc = audioContext.createOscillator();
                osc.type = 'sine';
                osc.frequency.setValueAtTime(freq, now);
                
                const gain = audioContext.createGain();
                const startTime = now + idx * 0.25;
                gain.gain.setValueAtTime(0.2, startTime);
                gain.gain.exponentialRampToValueAtTime(0.01, startTime + 0.4);
                
                osc.connect(gain);
                gain.connect(audioContext.destination);
                osc.start(startTime);
                osc.stop(startTime + 0.4);
            });
        } else {
            // Loss/sad sound - descending tones
            const notes = [349, 293, 246]; // F4, D4, B3
            notes.forEach((freq, idx) => {
                const osc = audioContext.createOscillator();
                osc.type = 'sine';
                osc.frequency.setValueAtTime(freq, now);
                
                const gain = audioContext.createGain();
                const startTime = now + idx * 0.25;
                gain.gain.setValueAtTime(0.2, startTime);
                gain.gain.exponentialRampToValueAtTime(0.01, startTime + 0.5);
                
                osc.connect(gain);
                gain.connect(audioContext.destination);
                osc.start(startTime);
                osc.stop(startTime + 0.5);
            });
        }
    } catch (e) {
        console.warn('Could not play game over sound:', e);
    }
}

function renderComments(lines, context) {
    const container = document.querySelector('.game-comments');
    if (!container) return;
    const textEl = document.getElementById('game-comments-text') || container;
    // Show only the most recent relevant message (not a log dump).
    if (!lines || !Array.isArray(lines) || lines.length === 0) return;
    // pick last message
    const raw = lines[lines.length - 1];
    if (raw == null) return;
    // normalize message: support strings or simple objects
    let msg = '';
    if (typeof raw === 'string') {
        msg = raw;
    } else if (raw && typeof raw === 'object') {
        // try common fields
        msg = raw.message || raw.text || raw.msg || JSON.stringify(raw);
    } else {
        msg = String(raw);
    }
    // sanitize: hide drawn card identities
    const sanitized = msg.replace(/draws\s+[^\s]+/i, 'draws a card');
    // Optional multiplayer context for perspective labeling
    let prefix = '';
    try {
        if (context && typeof context === 'object') {
            const localIndex = (window.currentMultiplayer && typeof window.currentMultiplayer.player_index === 'number')
                ? window.currentMultiplayer.player_index
                : (typeof context.player_index === 'number' ? context.player_index : null);
            const actorIndex = (typeof context.actor_index === 'number') ? context.actor_index : null;
            if (localIndex !== null && actorIndex !== null) {
                prefix = (actorIndex === localIndex) ? 'You: ' : 'Opponent: ';
            }
        }
    } catch (e) { /* best-effort only */ }
    // display single message inside the comments text span
    textEl.textContent = prefix + sanitized;
    try { console.log('[Comments]', { prefix, msg: sanitized }); } catch (e) {}
    // briefly highlight the comments box to draw attention
    container.classList.add('flash');
    // Play bell sound when animating
    playBellSound();
    setTimeout(() => container.classList.remove('flash'), 900);
}

function setTrackingBadge(text, type="info") {
    const badge = document.querySelector('.tracking-badge');
    if (!badge) return;
    badge.textContent = text;
    badge.classList.remove('attack','defend','draw','info');
    badge.classList.add(type);
}

/* -----------------------------
   INIT
----------------------------- */

window.onload = () => {
    createDrawButton();
    createHandScrollButtons();
    // Game will be created after user completes game-start modal
    // createGame(); // auto-start disabled
};

// --- Hand scroll buttons ---
function createHandScrollButtons() {
    const scrollWrapper = document.querySelector('.player-cards-scroll-wrapper');
    const gameTable = document.querySelector('.game-table');
    if (!scrollWrapper || !gameTable) return;

    // Create left scroll button (append to game-table, not scrollWrapper)
    const leftBtn = document.createElement('button');
    leftBtn.className = 'hand-scroll-btn hand-scroll-left';
    leftBtn.innerHTML = '<i class="fa-solid fa-chevron-left"></i>';
    leftBtn.setAttribute('aria-label', 'Scroll left');
    gameTable.appendChild(leftBtn);

    // Create right scroll button
    const rightBtn = document.createElement('button');
    rightBtn.className = 'hand-scroll-btn hand-scroll-right';
    rightBtn.innerHTML = '<i class="fa-solid fa-chevron-right"></i>';
    rightBtn.setAttribute('aria-label', 'Scroll right');
    gameTable.appendChild(rightBtn);

    // Scroll amount per click (in pixels)
    const scrollAmount = 200;

    leftBtn.addEventListener('click', () => {
        scrollWrapper.scrollBy({ left: -scrollAmount, behavior: 'smooth' });
    });

    rightBtn.addEventListener('click', () => {
        scrollWrapper.scrollBy({ left: scrollAmount, behavior: 'smooth' });
    });

    // Update button visibility based on scroll position and overflow
    function updateScrollButtons() {
        const hasOverflow = scrollWrapper.scrollWidth > scrollWrapper.clientWidth;
        
        if (!hasOverflow) {
            // No overflow - hide both buttons
            leftBtn.classList.remove('visible');
            rightBtn.classList.remove('visible');
            return;
        }

        const atStart = scrollWrapper.scrollLeft <= 5;
        const atEnd = scrollWrapper.scrollLeft >= scrollWrapper.scrollWidth - scrollWrapper.clientWidth - 5;
        
        // Show left button if not at start and has overflow
        if (atStart) {
            leftBtn.classList.remove('visible');
        } else {
            leftBtn.classList.add('visible');
        }
        
        // Show right button if not at end and has overflow
        if (atEnd) {
            rightBtn.classList.remove('visible');
        } else {
            rightBtn.classList.add('visible');
        }
    }

    scrollWrapper.addEventListener('scroll', updateScrollButtons);
    
    // Check on window resize
    window.addEventListener('resize', updateScrollButtons);
    
    // Check when cards are rendered (use MutationObserver)
    const observer = new MutationObserver(updateScrollButtons);
    observer.observe(scrollWrapper, { childList: true, subtree: true });
    
    // Initial update
    setTimeout(updateScrollButtons, 100);
}

// --- Draw button UI ---
function createDrawButton() {
    console.log("Creating Draw Button");
    if (document.getElementById('draw-button')) return;
    const handBox = document.querySelector('.player-cards-box');
    if (!handBox) return;
    const wrapper = document.createElement('div');
    wrapper.className = 'draw-button-wrapper';
    wrapper.style.display = 'none';

    const btn = document.createElement('button');
    btn.id = 'draw-button';
    btn.className = 'draw-button flash';
    btn.type = 'button';
    btn.setAttribute('aria-label', 'Draw a card');
    btn.innerHTML = '<span class="icon" aria-hidden="true">+</span><span>Draw Card</span>';
    wrapper.appendChild(btn);
    // Keep the action in normal hand layout, below the scrolling cards.
    handBox.appendChild(wrapper);

    btn.addEventListener('click', async () => {
        // disable to prevent double clicks
        btn.classList.add('disabled');
        try {
            await drawCard();
        } catch (e) {
            console.error('Draw failed', e);
        } finally {
            // re-enable after short delay
            setTimeout(() => btn.classList.remove('disabled'), 600);
        }
    });
}

function updateDrawButton(state) {
    console.log("DRAW BUTTON DEBUG: ",state.phase);
    try { console.log('[UI] updateDrawButton called, phase=', state && state.phase, 'defender=', state && state.defender, 'localPlayerIndex=', localPlayerIndex); } catch (e) {}
    let btn = document.getElementById('draw-button');
    // Ensure the draw button exists (create if missing)
    if (!btn) {
        if (typeof createDrawButton === 'function') createDrawButton();
        btn = document.getElementById('draw-button');
    }
    if (!btn)
        {
            console.log("Button not created or found");
            return;
        } 
    // Show only when it's DEFENSE phase and local player is defender (defender === 0)
    const visible = state && state.turn_actor === localPlayerIndex
        && (state.phase === 'DEFENSE' || state.can_draw_to_attack
            || (state.game_level === 2 && state.phase === 'ATTACK'));
    const gameTable = document.querySelector('.game-table');
    if (gameTable) gameTable.classList.toggle('has-draw-button', Boolean(visible));
    btn.parentElement.style.display = visible ? 'flex' : 'none';
    btn.style.display = visible ? 'flex' : 'none';
    if (visible) {
        // flash when available
        btn.classList.add('flash');
        console.log("Draw Button Flashing");
    } else {
        btn.classList.remove('flash');
        console.log("Draw Button Not Found");
    }
}

/* CARDS RENDERING AND AUTOMATION */

// Player card faces: themed PNG background per rank group (files in /static/images).
function playerCardBgClass(rank) {
    const map = { 'J': 'j', 'Q': 'q', 'K': 'k' };
    return map[String(rank).toUpperCase()] || '';
}

function renderCards(cards, lockedIndices = []) {
    console.log("[UI] Rendering cards:", cards);
    cards = cards.map(cardStr => {
        const rank = cardStr.slice(0, -1);
        const suit = cardStr.slice(-1);
        return { rank, suit };
    });
    const container = document.getElementById("player-cards");
    container.innerHTML = "";

    const overlap = 80; // px (about 80% overlap)

    cards.forEach((card, index) => {
        const div = document.createElement("div");
        div.className = "card player-card";
        div.tabIndex = 0;
        div.setAttribute('role', 'button');
        div.setAttribute('aria-label', `${card.rank} of ${card.suit}`);
        if (lockedIndices.includes(index)) {
            div.classList.add('penalty-locked');
            div.setAttribute('aria-disabled', 'true');
            div.title = 'Penalty card: unavailable for this defense';
        }
        // Real-deck coloring: clubs & spades are black (hearts/diamonds stay red)
        if (card.suit === "♠" || card.suit === "♣") div.className += " black-suit";
        div.style.left = `${index * overlap}px`;
        div.style.zIndex = index;

        div.innerHTML = `
            <div class="rank">${card.rank}</div>
            <div class="center">${card.suit}</div>
            <div class="suit">${card.suit}</div>
        `;

        // Player card face background per rank (see style.css)
        const cardBg = playerCardBgClass(card.rank);
        if (cardBg) div.className += ' player-card-' + cardBg + '-bg';

        div.addEventListener("click", () => onCardClick(index));
        div.addEventListener('keydown', (event) => {
            if (event.key !== 'Enter' && event.key !== ' ') return;
            event.preventDefault();
            onCardClick(index);
        });

        container.appendChild(div);
    });
}

// Return only the cards currently rendered in the player's hand container
function getHandCards() {
    const container = document.getElementById('player-cards');
    if (!container) return [];
    return Array.from(container.querySelectorAll('.card'));
}

// Broadcast selection telemetry is deliberately positional. The server
// authenticates the player and never receives card faces through this event.
function publishLiveCardSelection(positions) {
    const roomCode = getMultiplayerRoomCode();
    if (!roomCode || !window.socket) return;
    window.socket.emit('live_card_selection', {
        room_code: roomCode,
        positions: Array.isArray(positions) ? positions.slice(0, 3) : []
    });
}

// Interaction logic for card clicks 

function onCardClick(index) {
    if (currentState?.penalty_locked_indices?.includes(index)) return;
    const cards = getHandCards();
    console.log('[onCardClick] index:', index, 'currentState:', currentState, 'localPlayerIndex:', localPlayerIndex);
    if (currentState) {
        console.log('[onCardClick] phase:', currentState.phase, 'attacker:', currentState.attacker, 'defender:', currentState.defender);
    }

// Defense selection flow: when it's DEFENSE phase and human is defender
    if (currentState && currentState.phase === 'DEFENSE' && currentState.defender === localPlayerIndex) {
        // Toggle if the card is already selected (checks all selected indices, not just the first)
        const selIndex = defenseSelected.indexOf(index);
        if (selIndex >= 0) {
            cards[index].classList.remove('defense-first', 'defense-second', 'defense-third');
            defenseSelected.splice(selIndex, 1);
            publishLiveCardSelection(defenseSelected);
            hideDefendButtonIfNeeded();
            return;
        }

        // Hard cap at 3: ignore further clicks instead of resetting/clearing the selection
        if (defenseSelected.length >= 3) {
            return;
        }

        // Select the card with the correct visual class (1st/2nd/3rd)
        defenseSelected.push(index);
        publishLiveCardSelection(defenseSelected);
        cards[index].classList.add(defenseSelected.length === 1 ? 'defense-first'
                                      : defenseSelected.length === 2 ? 'defense-second'
                                      : 'defense-third');
        // Show the Defend button once 2 or 3 cards are selected
        if (defenseSelected.length >= 2) {
            showDefendButton();
        }
        return;
    }

    // Attack phase: raise/lower card mechanism
    if (currentState && currentState.phase === 'ATTACK' && currentState.attacker === localPlayerIndex) {
        // If this card is already raised, lower it
        if (raisedCardIndex === index) {
            lowerRaisedCard();
            return;
        }

        // Lower any other raised card first
        if (raisedCardIndex !== null) {
            lowerRaisedCard();
        }

        // Raise this card
        raiseCard(index);
        return;
    }
}

// New raise/lower card mechanism for attacks
function raiseCard(index) {
    const cards = getHandCards();
    if (!cards[index]) return;
    
    raisedCardIndex = index;
    cards[index].classList.add('raised');
    publishLiveCardSelection([index]);
    showPushButton();
    
    // Add click listener to document to lower card when clicking elsewhere
    setTimeout(() => {
        document.addEventListener('click', onDocumentClickWhileRaised, true);
    }, 0);
}

function lowerRaisedCard() {
    if (raisedCardIndex === null) return;
    
    const cards = getHandCards();
    if (cards[raisedCardIndex]) {
        cards[raisedCardIndex].classList.remove('raised');
    }
    
    raisedCardIndex = null;
    publishLiveCardSelection([]);
    hidePushButton();
    
    // Remove document click listener
    document.removeEventListener('click', onDocumentClickWhileRaised, true);
}

function onDocumentClickWhileRaised(e) {
    // Don't lower if clicking the raised card itself or the push button
    const cards = getHandCards();
    const pushBtn = document.getElementById('push-attack-btn');
    
    if (raisedCardIndex !== null && cards[raisedCardIndex]) {
        if (cards[raisedCardIndex].contains(e.target)) {
            return; // Clicked the raised card itself
        }
    }
    
    if (pushBtn && pushBtn.contains(e.target)) {
        return; // Clicked the push button
    }
    
    // Clicked elsewhere - lower the card
    lowerRaisedCard();
}

function showPushButton() {
    let btn = document.getElementById('push-attack-btn');
    if (!btn) {
        btn = document.createElement('button');
        btn.id = 'push-attack-btn';
        btn.className = 'btn push-attack-btn';
        btn.innerHTML = '<i class=\"fa-solid fa-arrow-up\"></i> Push to Attack';
        
        const handBox = document.querySelector('.player-cards-box');
        if (handBox) {
            handBox.appendChild(btn);
        } else {
            document.body.appendChild(btn);
        }
        
        btn.addEventListener('click', async () => {
            if (raisedCardIndex === null) return;
            const index = raisedCardIndex;
            const cards = getHandCards();
            const cardEl = cards[index];
            
            // Animate ghost card to pile
            if (cardEl) {
                await animateCardGhostToPile(cardEl);
            }
            
            lowerRaisedCard(); // Lower after animation
            await attack(index);
        });
    }
    btn.style.display = 'block';
}

function hidePushButton() {
    const btn = document.getElementById('push-attack-btn');
    if (btn) btn.style.display = 'none';
}

// Animate ghost card from player's hand to attack pile
function animateCardGhostToPile(cardEl) {
    return new Promise((resolve) => {
        const pile = document.getElementById('attack-pile');
        if (!pile || !cardEl) return resolve();

        const cardRect = cardEl.getBoundingClientRect();
        const pileRect = pile.getBoundingClientRect();

        // Create ghost card
        const ghost = document.createElement('div');
        ghost.className = 'card ghost entering';
        ghost.innerHTML = cardEl.innerHTML;
        document.body.appendChild(ghost);

        // Position at card's location
        ghost.style.left = cardRect.left + 'px';
        ghost.style.top = cardRect.top + 'px';
        ghost.style.width = cardRect.width + 'px';
        ghost.style.height = cardRect.height + 'px';

        requestAnimationFrame(() => {
            ghost.classList.add('visible');
            ghost.classList.remove('entering');
        });

        // Target: center of pile
        const targetX = pileRect.left + (pileRect.width / 2) - (cardRect.width / 2);
        const targetY = pileRect.top + (pileRect.height / 2) - (cardRect.height / 2);

        requestAnimationFrame(() => {
            const dx = targetX - cardRect.left;
            const dy = targetY - cardRect.top;
            ghost.style.transform = `translate(${dx}px, ${dy}px) scale(0.85)`;
        });

        const cleanup = () => {
            ghost.removeEventListener('transitionend', cleanup);
            ghost.classList.add('fade-out');
            setTimeout(() => { 
                try { ghost.remove(); } catch (e) {} 
                resolve(); 
            }, 240);
        };

        ghost.addEventListener('transitionend', cleanup);
        setTimeout(() => { if (document.body.contains(ghost)) { cleanup(); } }, 1000);
    });
}

function updateAttackZone() {
    // Deprecated: keeping for compatibility
}

function highlightFocusedCard(index) {
    // Deprecated: keeping for compatibility
}

function showDefendButton() {
    let btn = document.getElementById('defend-confirm-btn');
    if (!btn) {
        btn = document.createElement('button');
        btn.id = 'defend-confirm-btn';
        btn.className = 'btn defend-btn';
        btn.innerHTML = '<i class="fa-solid fa-shield"></i> Push to Defend';

        const handBox = document.querySelector('.player-cards-box');
        if (handBox) {
            handBox.appendChild(btn);
        } else {
            document.body.appendChild(btn);
        }

        btn.addEventListener('click', async () => {
            if (defenseSelected.length < 2 || defenseSelected.length > 3) return;

            const cards = getHandCards();
            const cardEls = defenseSelected.map(i => cards[i]).filter(Boolean);
            if (currentState?.game_level !== 2) {
                for (const cardEl of cardEls) {
                    if (cardEl) await animateCardGhostToPile(cardEl);
                }
            }

            await defend(defenseSelected.slice());
            clearDefenseSelections();
            hideDefendButton();
        });
    }
    btn.style.display = 'block';
}

function hideDefendButton() {
    const btn = document.getElementById('defend-confirm-btn');
    if (btn) btn.style.display = 'none';
}

function hideDefendButtonIfNeeded() {
    if (defenseSelected.length < 2) hideDefendButton();
}

function clearDefenseSelections() {
    const cards = getHandCards();
    defenseSelected.forEach(i => {
        if (cards[i]) cards[i].classList.remove('defense-first', 'defense-second', 'defense-third');
    });
    defenseSelected = [];
    publishLiveCardSelection([]);
}

function animateCardToAttackPile(cardEl) {
    const pile = document.getElementById("attack-pile");
    if (!pile) return;
    const pileRect = pile.getBoundingClientRect();

    // compute size so up to 3 cards fit inside pile horizontally
    const maxCardsAcross = 3;
    const cardMargin = 6; // px
    const cardWidth = Math.max(40, Math.floor((pileRect.width - (cardMargin * (maxCardsAcross + 1))) / maxCardsAcross));
    const cardHeight = Math.max(56, Math.floor(pileRect.height - 8));

    // remove previous attacker visual(s)
    // Remove previous attack group (attack + defense) so we always show
    // the current trio only.
    const prevAttack = pile.querySelectorAll('.pile-attack');
    prevAttack.forEach(el => el.remove());
    const prevDefense = pile.querySelectorAll('.pile-defense');
    prevDefense.forEach(el => el.remove());

    // create a new static duplicate for the pile
    const el = document.createElement('div');
    el.className = 'card pile-attack player-card entering';
    el.innerHTML = cardEl.innerHTML;
    el.style.width = cardWidth + 'px';
    el.style.height = cardHeight + 'px';
    el.style.display = 'inline-block';
    el.style.margin = cardMargin + 'px';
    el.style.verticalAlign = 'top';

    pile.appendChild(el);

    // Flash attack zone when card lands - trigger immediately
    const zone = document.getElementById("attack-zone");
    if (zone) {
        console.log('[FLASH] Triggering attack-zone flash');
        zone.classList.add('flash');
        setTimeout(() => {
            zone.classList.remove('flash');
            console.log('[FLASH] Removed flash class');
        }, 600);
    } else {
        console.warn('[FLASH] Attack zone element not found!');
    }

    // remove the source card from the player's hand immediately so it
    // disappears from the drop zone and the hand UI while we wait for
    // the server/AI to respond. fetchState() will re-render authoritative
    // hand later.
    try {
        const handContainer = document.getElementById('player-cards');
        if (handContainer && handContainer.contains(cardEl)) {
            cardEl.remove();
        }
    } catch (e) {
        console.warn('Failed to remove cardEl from hand:', e);
    }
    // trigger enter animation
    requestAnimationFrame(() => {
        el.classList.remove('entering');
    });
}


function animateDefenseToAttackPile(cardEls) {
    const pile = document.getElementById("attack-pile");
    if (!pile) return;
    const pileRect = pile.getBoundingClientRect();

    const maxCardsAcross = 3;
    const cardMargin = 6;
    const cardWidth = Math.max(40, Math.floor((pileRect.width - (cardMargin * (maxCardsAcross + 1))) / maxCardsAcross));
    const cardHeight = Math.max(56, Math.floor(pileRect.height - 8));

    cardEls.forEach((cardEl, i) => {
        const el = document.createElement('div');
        el.className = 'card pile-defense player-card entering';
        el.innerHTML = cardEl.innerHTML;
        el.style.width = cardWidth + 'px';
        el.style.height = cardHeight + 'px';
        el.style.display = 'inline-block';
        el.style.margin = cardMargin + 'px';
        el.style.verticalAlign = 'top';

        pile.appendChild(el);
        // trigger enter animation
        requestAnimationFrame(() => el.classList.remove('entering'));
    });
}





