(function(){
// Multiplayer client helper to integrate Socket.IO lobby with in-page game.html UI
'use strict';

// Reuse existing socket if available, otherwise create one
var socket = window.socket || (window.io ? io({ transports: window.socketTransports || ['polling', 'websocket'] }) : null);
if (!socket) {
    console.warn('Socket.IO not available for multiplayer-client.js');
};

// Track max observed hand counts for progress bars
window.currentMultiplayerProgress = window.currentMultiplayerProgress || { meMax: 0, oppMax: 0 };

function updateMultiplayerProgressBars(state, player_index) {
    if (!state || !Array.isArray(state.players)) return;
    var me = state.players[player_index] || {};
    var opp = state.players[player_index === 0 ? 1 : 0] || {};
    var meCount = Array.isArray(me.hand) ? me.hand.length : (me.hand_count || 0);
    var oppCount = Array.isArray(opp.hand) ? opp.hand.length : (opp.hand_count || 0);

    // Update maxes
    if (meCount > window.currentMultiplayerProgress.meMax) window.currentMultiplayerProgress.meMax = meCount;
    if (oppCount > window.currentMultiplayerProgress.oppMax) window.currentMultiplayerProgress.oppMax = oppCount;
    var meMax = Math.max(1, window.currentMultiplayerProgress.meMax);
    var oppMax = Math.max(1, window.currentMultiplayerProgress.oppMax);

    var cont = document.getElementById('leader-progess-bars-cont');
    if (!cont) return;
    var userCont = cont.querySelector('.user-progress-bar-cont');
    var oppCont = cont.querySelector('.opponent-progress-bar-cont');

    function setBar(container, current, max, isWinner) {
        if (!container) return;
        var fill = container.querySelector('.user-progress-fill');
        var text = container.querySelector('.user-progress-text');
        var pct = Math.round(((max - current) / max) * 100);
        if (fill) {
            fill.style.width = pct + '%';
            fill.classList.toggle('winner', !!isWinner);
            fill.classList.toggle('loser', !isWinner);
        }
        if (text) text.textContent = pct + '%';
        container.classList.toggle('winner', !!isWinner);
        container.classList.toggle('loser', !isWinner);
    }

    var mePct = Math.round(((meMax - meCount) / meMax) * 100);
    var oppPct = Math.round(((oppMax - oppCount) / oppMax) * 100);
    var meIsLeader = mePct >= oppPct; // green goes to highest percentage
    setBar(userCont, meCount, meMax, meIsLeader);
    setBar(oppCont, oppCount, oppMax, !meIsLeader);
}

function updateTurnIndicator(state, player_index) {
    try {
        var el = document.getElementById('turn-indicator');
        if (!el) return;
        var isMyTurn = state && state.turn_actor === player_index;
        var oppName = (typeof window.opponentName === 'string' && window.opponentName.length > 0) ? window.opponentName : 'Opponent';
        var myName = (document.querySelector('header .controls span.btn-glass') || {}).textContent || 'You';
        var name = isMyTurn ? myName : oppName;
        var icon = isMyTurn ? '🟦' : '🟫';
        // Show concise text
        if (typeof setTurnIndicatorLabel === 'function') setTurnIndicatorLabel(icon + ' Turn: ' + name.trim());
        else el.textContent = icon + ' Turn: ' + name.trim();
        el.classList.toggle('your-turn', isMyTurn);
        el.classList.toggle('opponent-turn', !isMyTurn);
        el.classList.add('visible');
    } catch (e) {}
}

window.multiplayerCreateRoom = function(options) {
    if (!socket) return;
    var payload = {
        card_count: options && options.card_count ? options.card_count : 6,
        bet_amount: options && typeof options.bet_amount === 'number' ? options.bet_amount : (options && options.bet ? options.bet : 0),
        bet_type: options && options.bet_type ? options.bet_type : 'fake'
    };
    console.log('multiplayerCreateRoom ->', payload);
    socket.emit('create_room', payload);
};

// Helper to detect if we're on the game page (rendered game UI)
function isGamePage() {
    return !!document.getElementById('player-cards');
};

function setMatchConnectionStatus(state, label) {
    var target = document.getElementById('match-connection-status');
    if (!target) return;
    target.classList.remove('connected', 'reconnecting');
    if (state) target.classList.add(state);
    while (target.firstChild) target.removeChild(target.firstChild);
    var icon = document.createElement('i');
    icon.className = 'fa-solid fa-circle';
    icon.setAttribute('aria-hidden', 'true');
    target.appendChild(icon);
    target.appendChild(document.createTextNode(' ' + label));
}

function updateMatchupNames(myName, opponentName) {
    var values = [
        ['matchup-me-name', myName],
        ['score-me-name', myName],
        ['matchup-opponent-name', opponentName],
        ['score-opponent-name', opponentName]
    ];
    values.forEach(function (entry) {
        if (!entry[1]) return;
        var target = document.getElementById(entry[0]);
        if (target) target.textContent = entry[1];
    });
}

function updateMatchupCredits(yourCredit, opponentCredit) {
    if (!window.PlayerCredit) return;
    [['me', yourCredit], ['opponent', opponentCredit]].forEach(function ([role, credit]) {
        if (typeof credit === 'undefined') return;
        document.querySelectorAll('[data-game-credit="' + role + '"]').forEach(function (target) {
            window.PlayerCredit.set(target, credit, target.hasAttribute('data-show-points'));
        });
    });
}

function setPlayerAvatar(role, url) {
    var images = document.querySelectorAll('[data-player-avatar="' + role + '"]');
    Array.prototype.forEach.call(images, function (image) {
        var fallback = image.parentElement && image.parentElement.querySelector('.player-avatar-fallback');
        function useFallback() {
            image.hidden = true;
            if (fallback) fallback.hidden = false;
        }
        function showImage() {
            image.hidden = false;
            if (fallback) fallback.hidden = true;
        }
        var source = url === undefined ? image.getAttribute('src') : url;
        image.onload = showImage;
        image.onerror = useFallback;
        useFallback();
        if (!source) {
            image.removeAttribute('src');
            return;
        }
        if (image.getAttribute('src') !== source) image.src = source;
        if (image.complete && image.naturalWidth > 0) showImage();
    });
}

function initializeMatchupDisplay() {
    setPlayerAvatar('me');
    setPlayerAvatar('opponent');
    if (socket && socket.connected) {
        setMatchConnectionStatus('connected', 'Connected');
    }
}

// Minimal state applier: sets counts and dumps state for debugging
function applyStateToUI(state, player_index) {
    try {
        var myCountEl = document.getElementById('card-count-me');
        var oppCountEl = document.getElementById('card-count-opponent');
        if (myCountEl && oppCountEl && state && state.players) {
            var me = state.players[player_index];
            var opp = state.players[player_index === 0 ? 1 : 0];
            var myCount = Array.isArray(me.hand) ? me.hand.length : (me.hand_count || 0);
            var oppCount = Array.isArray(opp.hand) ? opp.hand.length : (opp.hand_count || 0);
            myCountEl.textContent = myCount;
            oppCountEl.textContent = oppCount;
        }
        var statePre = document.getElementById('state');
        if (statePre) {
            statePre.textContent = JSON.stringify(state, null, 2);
        }
    } catch (e) {
        console.error('Error applying state to UI', e);
    }
}

// Generate and render a multiplayer comment snippet regardless of engine ui_log
function renderMultiplayerCommentFromPayload(payload) {
    try {
        var gs = payload && payload.game_state ? payload.game_state : (payload && payload.state ? payload.state : {});
        var action = payload && payload.action ? payload.action : null;
        var actorIndex = (typeof payload.actor_index === 'number') ? payload.actor_index : null;
        var localIndex = (window.currentMultiplayer && typeof window.currentMultiplayer.player_index === 'number')
            ? window.currentMultiplayer.player_index
            : (typeof payload.player_index === 'number' ? payload.player_index : 0);
        // Resolve human-friendly names
        function getLocalUsername() {
            try {
                var el = document.querySelector('header .controls span.btn-glass');
                var txt = el && el.textContent ? el.textContent.trim() : null;
                if (txt && txt.length > 0) return txt;
            } catch (e) {}
            return 'You';
        }
        function resolveNames(locIdx) {
            var meName = getLocalUsername();
            var oppName = (typeof window.opponentName === 'string' && window.opponentName.length > 0) ? window.opponentName : 'Opponent';
            return (locIdx === 0) ? {0: meName, 1: oppName} : {0: oppName, 1: meName};
        }
        var names = resolveNames(localIndex);
        var actorName = (actorIndex !== null && names.hasOwnProperty(actorIndex)) ? names[actorIndex] : null;
        var otherIndex = (actorIndex === 0 ? 1 : (actorIndex === 1 ? 0 : (localIndex === 0 ? 1 : 0)));
        var otherName = names[otherIndex];
        function currentTurnName() {
            try {
                if (!gs) return null;
                var phase = gs.phase;
                return names[gs.turn_actor];
            } catch (e) { return null; }
        }

        // Build neutral message (perspective label is added by renderComments via context)
        var msg = null;
        if (action === 'attack') {
            var atk = (gs && (gs.attack_card || (Array.isArray(gs.attack_pile) && gs.attack_pile[gs.attack_pile.length-1]))) || null;
            msg = '⚔️ ' + (actorName ? (actorName + ' attacked') : 'Attacked') + (atk ? (" with '" + atk + "'") : '');
            var tn = currentTurnName(); if (tn) msg += `. ${tn} to defend.`;
        } else if (action === 'defend') {
            var r = payload && payload.result ? payload.result : null;
            var dc = (r && Array.isArray(r.defence_cards)) ? r.defence_cards : ((r && Array.isArray(r.used_cards)) ? r.used_cards : []);
            var atkCard = gs && gs.attack_card ? gs.attack_card : null;
            var defenceStr = (dc && dc.length) ? (" '" + dc.join("' + '") + "'") : '';
            msg = '🛡️ ' + (actorName ? (actorName + ' defended') : 'Defended') + (defenceStr ? (' with' + defenceStr) : '') + (atkCard ? (` against ${otherName}'s '${atkCard}'`) : '');
            var tn2 = currentTurnName(); if (tn2) msg += `. It's ${tn2}'s turn.`;
        } else if (action === 'draw') {
            var atk2 = gs && gs.attack_card ? gs.attack_card : null;
            msg = '😬 ' + (actorName ? (actorName + ' failed to defend') : 'Failed to defend') + (atk2 ? (` against ${otherName}'s '${atk2}'`) : '') + ' and draws a card.';
            var tn3 = currentTurnName(); if (tn3) msg += ` It's ${tn3}'s turn again.`;
            if (payload.result?.drew_to_attack) {
                msg = (actorName || 'Attacker') + ' used the draw option to continue play.';
            }
        } else if (action === 'rule8_drop') {
            if (payload.result?.dropped) {
                msg = (actorName || 'Attacker') + ' dropped ' + payload.result.dropped + ' to Trail.';
            }
        } else if (action === 'rule8_crash') {
            if (typeof payload.result?.crashed === 'boolean') {
                msg = (actorName || 'Defender') + (payload.result.crashed
                    ? ' crashed the Trail and takes the next turn.'
                    : ' let the Trail card pass.');
            }
        } else if (action === 'start') {
            // initial frame
            var turnPhase = gs && gs.phase ? gs.phase : null;
            var tn4 = currentTurnName();
            msg = '🎮 ' + (turnPhase ? ('Phase: ' + turnPhase) : 'Game started') + (tn4 ? (` — ${tn4} to play`) : '');
        }

        if (!msg) {
            // Fallback on phase change
            var phase = gs && gs.phase ? gs.phase : null;
            if (phase === 'ATTACK') msg = '🎯 Attacker is choosing a card';
            else if (phase === 'DEFENSE') msg = '🛡️ Defender is responding';
            else if (phase === 'RULE_8') msg = '🧊 Trailing in progress';
            else if (phase === 'GAME_OVER') msg = '🏆 Game over';
        }

        if (msg && typeof renderComments === 'function') {
            renderComments([msg], { actor_index: actorIndex, player_index: localIndex });
        }
    } catch (e) {
        try { console.warn('[multiplayer-client] renderMultiplayerCommentFromPayload failed', e); } catch (_e) {}
    }
}

// Handle game_started: if on game page, initialize without redirect
if (socket) {
    socket.on('connect', function() {
        setMatchConnectionStatus('connected', 'Connected');
        if (typeof hideTurnTimeoutBanner === 'function') hideTurnTimeoutBanner();
        if (window.tournamentRoomCode) {
            socket.emit('reconnect_to_room', { room_code: window.tournamentRoomCode });
        }
    });

    socket.on('disconnect', function () {
        setMatchConnectionStatus('reconnecting', 'Reconnecting');
    });

    socket.on('game_started', function(data) {
        console.debug('[multiplayer-client] game_started', data);
        // If the server intends to redirect to /game/<room_code> we will instead initialize in-page
        if (isGamePage()) {
            window.currentMultiplayer = {
                game_id: data.game_id,
                room_code: data.room_code,
                player_index: data.your_player_index,
                your_turn: data.your_turn,
                turn_deadline: data.turn_deadline
            };
            if (typeof setLocalPlayerIndex === 'function') setLocalPlayerIndex(data.your_player_index);
            // Apply masked state provided by server
            applyStateToUI(data.state, data.your_player_index);
                // Ensure draw button exists for multiplayer clients
                if (typeof createDrawButton === 'function') createDrawButton();
            // Populate global game variables so existing UI logic (renderState, attack/defend flows)
            // works unchanged for multiplayer.
            try {
                // Assign to the global identifiers used by game.js (these are declared with let)
                try { gameId = data.game_id; } catch (e) { window.gameId = data.game_id; }
                try { currentState = data.state; } catch (e) { window.currentState = data.state; }
                try { sessionStorage.setItem('game_id', data.game_id); } catch (e) {}
                if (typeof renderState === 'function') renderState(data.state);
            } catch (e) {
                console.error('[multiplayer-client] failed to set global game state', e);
            }
            try {
                // If server provided full hand for this player, render cards
                var me = data.state.players[data.your_player_index];
                if (me && Array.isArray(me.hand) && typeof renderCards === 'function') {
                    renderCards(me.hand, data.state.penalty_locked_indices || []);
                }

                var mini = data.state;
                if (typeof updateAgent === 'function') updateAgent(mini);
                if (typeof renderComments === 'function') renderComments(mini.ui_log, { actor_index: null, player_index: data.your_player_index });
                if (typeof updateDrawButton === 'function') updateDrawButton(mini);
            } catch (e) { console.error('[multiplayer-client] error applying full UI update', e); }
            // Hard-coded multiplayer commentary snippet on start
            renderMultiplayerCommentFromPayload({ state: data.state, player_index: data.your_player_index, action: 'start' });
            // Close lobby modal if open
            if (typeof closeLobbyModal === 'function') closeLobbyModal();
            // Focus UI or show message
            if (data.your_turn) {
                // Optionally notify player
                console.log('It is your turn');
            }
            updateMatchupNames(data.your_username, data.opponent_username);
            updateMatchupCredits(data.your_credit, data.opponent_credit);
            // Update brand with current bet total if provided
            try {
                var betTotal = data.bet_total;
                if (typeof betTotal !== 'undefined' && betTotal !== null) {
                    var brandEl = document.querySelector('.brand');
                    if (brandEl) brandEl.textContent = '🎁' + window.formatGameAmount(betTotal);
                }
            } catch (e) {}
            // Update progress bars for multiplayer
            try { updateMultiplayerProgressBars(data.state, data.your_player_index); } catch (e) {}
            // Update turn indicator
            try { updateTurnIndicator(data.state, data.your_player_index); } catch (e) {}
            // Start/stop the turn countdown timer
            try {
                if (typeof startTurnCountdown === 'function') startTurnCountdown(data.turn_deadline, !!data.your_turn);
            } catch (e) {}
            window.advancedGameUI?.sync({state: data.state, playerSeat: data.your_player_index,
                room: data.room_code, turnDeadline: data.turn_deadline, gameSocket: socket});
            window.activeGameRollUI?.sync({state: data.state, playerSeat: data.your_player_index,
                room: data.room_code, gameSocket: socket});
            window.gameOfficial?.showRollNotice({state: data.state, socket, room: data.room_code,
                player: {roll_notice_acknowledged: data.state.roll_notice_acknowledged}});
        } else {
            // Not on game page - fallback to redirect behavior
            try { window.location.href = '/game/' + data.room_code; } catch (e) { console.error(e); }
        }
    });

    socket.on('game_update', function(payload) {
        // payload: { game_state, player_index, is_my_turn, action, result, turn_deadline }
        console.debug('[multiplayer-client] game_update', payload);
        if (isGamePage()) {
            if (typeof setLocalPlayerIndex === 'function') setLocalPlayerIndex(payload.player_index);
            // Capture previous state before applying update to decide animations
            var prevState = null;
            try { prevState = (typeof currentState !== 'undefined') ? currentState : window.currentState; } catch (e) {}

            applyStateToUI(payload.game_state, payload.player_index);
            try {
                var me = payload.game_state.players[payload.player_index];
                // Render actual cards for this player when provided
                if (me && Array.isArray(me.hand) && typeof renderCards === 'function') {
                    renderCards(me.hand, payload.game_state.penalty_locked_indices || []);
                }

                var mini = payload.game_state;
                if (typeof updateAgent === 'function') updateAgent(mini);
                if (typeof renderComments === 'function') renderComments(mini.ui_log, { actor_index: payload.actor_index, player_index: payload.player_index });
                if (typeof updateDrawButton === 'function') updateDrawButton(mini);

                // Animate defense cards landing in the attack pile when a defend action occurs
                try {
                    var action = payload && payload.action;
                    var result = payload && payload.result;
                    var actorIndex = (typeof payload.actor_index === 'number') ? payload.actor_index : null;
                    var defenceCards = null;
                    if (result) {
                        // result may be a Flask Response-JSON already parsed by server emit
                        defenceCards = result.defence_cards || result.used_cards || null;
                    }
                    if (action === 'defend' && Array.isArray(defenceCards) && defenceCards.length > 0) {
                        // Prefer authoritative actorIndex if provided by server
                        var localIndex = (window.currentMultiplayer && typeof window.currentMultiplayer.player_index === 'number')
                            ? window.currentMultiplayer.player_index
                            : payload.player_index;

                        var localWasDefender = false;
                        if (actorIndex !== null) {
                            localWasDefender = (actorIndex === localIndex);
                        } else {
                            // Legacy inference using prevState
                            localWasDefender = !!(prevState && prevState.phase === 'DEFENSE' && prevState.defender === localIndex);
                            if (!localWasDefender) {
                                // Fallback heuristic: check hand count drop
                                var prevMe = null, nowMe = null;
                                try {
                                    if (prevState && Array.isArray(prevState.players)) prevMe = prevState.players[localIndex];
                                    if (payload.game_state && Array.isArray(payload.game_state.players)) nowMe = payload.game_state.players[localIndex];
                                    var prevCount = (prevMe && Array.isArray(prevMe.hand)) ? prevMe.hand.length : (prevMe ? prevMe.hand_count : null);
                                    var nowCount = (nowMe && Array.isArray(nowMe.hand)) ? nowMe.hand.length : (nowMe ? nowMe.hand_count : null);
                                    if (typeof prevCount === 'number' && typeof nowCount === 'number' && (prevCount - nowCount) >= 2) localWasDefender = true;
                                } catch (e) { /* ignore */ }
                            }
                        }

                        if (localWasDefender && typeof animateUserDefense === 'function') {
                            animateUserDefense(defenceCards);
                        } else if (typeof animateOpponentDefense === 'function') {
                            animateOpponentDefense(defenceCards);
                        }
                    }
                } catch (animErr) {
                    console.warn('[multiplayer-client] defence animation skipped:', animErr);
                }
                // Ensure a multiplayer comment appears even if ui_log is empty
                renderMultiplayerCommentFromPayload(payload);
            } catch (e) { console.error('[multiplayer-client] error applying game_update UI', e); }
            // Ensure global state mirrors server update so UI handlers see authoritative state
            try {
                try { currentState = payload.game_state; } catch (e) { window.currentState = payload.game_state; }
                if (payload.game_id) try { gameId = payload.game_id; } catch (e) { window.gameId = payload.game_id; }
                if (typeof renderState === 'function') renderState(payload.game_state);
            } catch (e) { /* non-fatal */ }
            window.currentMultiplayer = window.currentMultiplayer || {};
            // Tournament/reconnect flows only ever receive 'game_update' (they never get
            // 'game_started'), so the room_code/game_id that game.js relies on to pick the
            // socket path must be populated here as well — otherwise actions silently fall
            // back to the single-player REST endpoints and the local AI can play our hand.
            window.currentMultiplayer.room_code = payload.room_code || window.currentMultiplayer.room_code || window.tournamentRoomCode || null;
            if (payload.game_id) window.currentMultiplayer.game_id = payload.game_id;
            if (payload.player_index === 0 || payload.player_index === 1) window.currentMultiplayer.player_index = payload.player_index;
            window.currentMultiplayer.your_turn = payload.is_my_turn;
            window.currentMultiplayer.turn_deadline = payload.turn_deadline;
            window.advancedGameUI?.sync({state: payload.game_state, playerSeat: payload.player_index,
                room: window.currentMultiplayer.room_code, turnDeadline: payload.turn_deadline, gameSocket: socket});
            window.activeGameRollUI?.sync({state: payload.game_state, playerSeat: payload.player_index,
                room: window.currentMultiplayer.room_code, gameSocket: socket});
            window.gameOfficial?.showRollNotice({state: payload.game_state, socket,
                room: window.currentMultiplayer.room_code,
                player: {roll_notice_acknowledged: payload.game_state.roll_notice_acknowledged}});
            updateMatchupNames(payload.your_username, payload.opponent_username);
            updateMatchupCredits(payload.your_credit, payload.opponent_credit);
            // Start/stop the turn countdown timer
            try {
                if (typeof startTurnCountdown === 'function') startTurnCountdown(payload.turn_deadline, !!payload.is_my_turn);
            } catch (e) {}
            // Update progress bars and turn indicator
            try { updateMultiplayerProgressBars(payload.game_state, payload.player_index); } catch (e) {}
            try { updateTurnIndicator(payload.game_state, payload.player_index); } catch (e) {}
            // Update brand if server included bet_total in this update
            try {
                var b = (typeof payload.bet_total !== 'undefined' && payload.bet_total !== null) ? payload.bet_total : (payload.game_state && payload.game_state.bet_total);
                if (typeof b !== 'undefined' && b !== null) {
                    var brandEl2 = document.querySelector('.brand');
                    if (brandEl2) brandEl2.textContent = '🎁' + window.formatGameAmount(b);
                }
            } catch (e) {}
        }
    });

    // Turn expired / auto-played notices. The server emits this when a deadline
    // passed: either a late real move was accepted (accepted: true), or a truly
    // absent player was auto-played (accepted: false, auto_played_card set).
    socket.on('turn_timeout', function(payload) {
        console.warn('[multiplayer-client] turn_timeout', payload);
        if (typeof showTurnTimeoutBanner === 'function') {
            var msg = (payload && payload.message) ? payload.message : 'Your turn expired';
            if (payload && payload.auto_played_card) msg = msg + ' (' + payload.auto_played_card + ')';
            showTurnTimeoutBanner(msg);
        }
        try {
            if (typeof stopTurnCountdown === 'function') stopTurnCountdown();
        } catch (e) {}
    });

    socket.on('opponent_disconnected', function(data) {
        console.warn('[multiplayer-client] opponent_disconnected', data);
        if (isGamePage()) {
            setMatchConnectionStatus('reconnecting', 'Opponent offline');
            // Show a temporary notice
            var agentText = document.getElementById('agent-text');
            if (window.hybridPanel) {
                window.hybridPanel.setMessage('safety', 'Opponent disconnected - waiting for reconnection...');
            } else if (agentText) {
                agentText.textContent = 'Opponent disconnected - waiting for reconnection...';
            }
        }
    });

    socket.on('opponent_reconnected', function(data) {
        console.debug('[multiplayer-client] opponent_reconnected', data);
        if (isGamePage()) {
            if (typeof hideTurnTimeoutBanner === 'function') hideTurnTimeoutBanner();
            setMatchConnectionStatus('connected', 'Connected');
            var agentText = document.getElementById('agent-text');
            if (window.hybridPanel) {
                window.hybridPanel.clearMessage('safety');
                window.hybridPanel.setMessage('status', 'Opponent reconnected - game resumed', {ttl: 5000});
            } else if (agentText) {
                agentText.textContent = 'Opponent reconnected - game resumed';
            }
        }
    });

    // Capture opponent name for in-page commentary
    socket.on('opponent_joined', function(data){
        if (data && typeof data.opponent_username === 'string') {
            window.opponentName = data.opponent_username;
            updateMatchupNames(null, data.opponent_username);
            updateMatchupCredits(undefined, data.opponent_credit);
            setPlayerAvatar('opponent', data.opponent_avatar_url || null);
        }
    });

    socket.on('official_ruling', function(ruling) {
        if (isGamePage()) window.pendingOfficialRuling = ruling;
    });

    // Show game-over modal on both clients simultaneously (multiplayer)
    socket.on('game_over', function(data) {
        window.activeGameRollUI?.hide();
        if (typeof stopTurnCountdown === 'function') stopTurnCountdown();
        console.debug('[multiplayer-client] game_over', data);
        if (!isGamePage()) return;
        var seat = window.currentMultiplayer?.player_index;
        if ((seat === 0 || seat === 1) && Array.isArray(data?.player_credits)) {
            updateMatchupCredits(data.player_credits[seat], data.player_credits[1 - seat]);
        }
        try {
            // persist prize pool for modal display logic
            if (typeof sessionStorage !== 'undefined' && data && typeof data.prize_pool !== 'undefined') {
                sessionStorage.setItem('prize_pool', String(data.prize_pool || 0));
            }
        } catch (e) {}

        // Stash tournament_info so showGameModal() can apply tournament-specific CTAs
        try {
            window.tournamentInfo = (data && data.tournament_info) ? data.tournament_info : null;
        } catch (e) {}

        try {
            // Update global state and render final frame
            var finalState = data && data.state ? data.state : null;
            if (finalState) {
                try { currentState = finalState; } catch (e) { window.currentState = finalState; }
                if (typeof renderState === 'function') renderState(finalState);
                // render comments from final ui_log
                if (finalState.ui_log && typeof renderComments === 'function') renderComments(finalState.ui_log, { actor_index: null, player_index: (window.currentMultiplayer && window.currentMultiplayer.player_index) });
                // Also render a multiplayer summary line
                renderMultiplayerCommentFromPayload({ game_state: finalState, player_index: (window.currentMultiplayer && window.currentMultiplayer.player_index), action: 'game_over' });
            }
        } catch (e) {
            console.warn('[multiplayer-client] error applying game_over state', e);
        }
    });

    // Receive personal balance after game over and update modal
    socket.on('game_over_personal', function(payload){
        if (typeof stopTurnCountdown === 'function') stopTurnCountdown();
        try {
            if (!isGamePage()) return;
            var nb = payload && payload.your_new_balance;
            if (!nb) return;
            var finalBalanceEl = document.getElementById('final-balance');
            if (finalBalanceEl) {
                var val = window.gameBalanceType === 'fake'
                    ? (typeof nb.fake === 'number' ? nb.fake : null)
                    : (typeof nb.real === 'number' ? nb.real : null);
                if (val !== null) {
                    finalBalanceEl.textContent = window.formatGameAmount(val);
                }
            }
        } catch (e) {
            try { console.warn('[multiplayer-client] game_over_personal handler failed', e); } catch(_e){}
        }
    });
}

// Expose helper to request rejoin
window.multiplayerRejoin = function(room_code) {
    if (!socket) return;
    socket.emit('reconnect_to_room', { room_code: room_code });
};

document.addEventListener('DOMContentLoaded', initializeMatchupDisplay);

})();
