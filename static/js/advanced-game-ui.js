(function () {
    'use strict';

    const ranks = ['A', '2', '3', '4', '5', '6', '7', '8', '9', '10', 'J', 'Q', 'K'];
    const winning = new Set(['A', '2', '3']);
    let layer;
    let draft = [];
    let draftTouched = false;
    let activeRoom = null;
    let seat = null;
    let deadline = null;
    let count = 6;
    let selected = false;
    let submitting = false;
    let selectionError = '';
    let socket;
    let arenaMode = false;
    let claimButton;
    let claimToken = null;
    let lastOfficialKey = null;
    let claimIndicator;
    let claimFrame;
    let claimDeadline = null;
    let responseDeadline = null;
    let claimState = null;
    let pendingClaim = false;

    function secondsLeft() {
        return claimDeadline ? Math.max(0, Math.ceil((claimDeadline - Date.now()) / 1000)) : 0;
    }

    function paintClaim() {
        if (!claimState || claimState.game_over || claimState.phase === 'GAME_OVER'
                || document.querySelector('.game-over-modal-cont.show-game-over')) {
            if (claimFrame) claimFrame.hidden = true;
            if (claimIndicator) claimIndicator.hidden = true;
            if (claimButton) claimButton.hidden = true;
            return;
        }
        const remaining = secondsLeft();
        const awaitingDefense = claimState.claim_submitted && claimState.phase === 'DEFENSE';
        const responseRemaining = responseDeadline ? Math.max(0, Math.ceil((responseDeadline - Date.now()) / 1000)) : 0;
        const claimRemaining = claimState.phase === 'CLAIM' ? responseRemaining : remaining;
        if (claimFrame) claimFrame.hidden = !awaitingDefense;
        if (claimIndicator) {
            claimIndicator.hidden = !awaitingDefense;
            if (awaitingDefense) claimIndicator.textContent = claimState.claim_eligible === seat
                ? `Claim sent - waiting for defense (${responseRemaining}s)`
                : `Win claimed! Defend within ${responseRemaining}s`;
        }
        if (claimButton && !claimButton.hidden) {
            if (!pendingClaim && !awaitingDefense && claimRemaining === 0) {
                claimButton.hidden = true;
            } else if (pendingClaim) claimButton.textContent = 'Sending claim...';
            else if (awaitingDefense && claimState.claim_eligible === seat)
                claimButton.textContent = `Claimed - ${responseRemaining}s`;
            else if (claimState.phase === 'DEFENSE' && claimState.attacker === seat)
                claimButton.textContent = `Claim win - ${claimRemaining}s`;
            else if (claimState.phase === 'CLAIM' && claimState.turn_actor === seat)
                claimButton.textContent = `Claim win - ${claimRemaining}s`;
            else claimButton.textContent = 'Claim win';
        }
    }

    function ensureClaimIndicator() {
        if (claimIndicator) return;
        claimIndicator = document.createElement('div');
        claimIndicator.className = 'advanced-claim-indicator';
        claimIndicator.setAttribute('role', 'status');
        claimIndicator.setAttribute('aria-live', 'polite');
        claimIndicator.hidden = true;
        document.documentElement.appendChild(claimIndicator);
        claimFrame = document.createElement('div');
        claimFrame.className = 'advanced-claim-frame';
        claimFrame.hidden = true;
        document.documentElement.appendChild(claimFrame);
        setInterval(paintClaim, 250);
    }

    function clearClaimDisplay() {
        claimState = null;
        claimDeadline = null;
        responseDeadline = null;
        pendingClaim = false;
        if (claimButton) claimButton.hidden = true;
        if (claimIndicator) claimIndicator.hidden = true;
        if (claimFrame) claimFrame.hidden = true;
    }

    function ensureModal() {
        if (layer) return layer;
        layer = document.createElement('div');
        layer.className = 'starting-hand-backdrop';
        layer.hidden = true;
        layer.innerHTML = `<section class="starting-hand-dialog" role="dialog" aria-modal="true" aria-labelledby="starting-hand-title">
            <img src="/static/images/ref-mvelo.webp" alt="Ref Mvelo, game official">
            <h2 id="starting-hand-title">Choose your starting cards</h2>
            <p>Pick <strong id="starting-hand-count"></strong> ranks. Up to two of one rank and three A, 2 or 3 cards combined. Suits are shuffled by Ref Mvelo.</p>
            <div class="starting-hand-ranks" id="starting-hand-ranks"></div>
            <p class="starting-hand-countdown" id="starting-hand-countdown" role="timer"></p>
            <p class="starting-hand-status" id="starting-hand-status" role="status"></p>
            <div class="starting-hand-actions"><button type="button" id="starting-hand-confirm">Use these cards</button><button type="button" id="starting-hand-skip">Skip to game</button></div>
        </section>`;
        document.documentElement.appendChild(layer);
        const grid = layer.querySelector('#starting-hand-ranks');
        ranks.forEach(rank => {
            const button = document.createElement('button');
            button.type = 'button';
            button.dataset.rank = rank;
            grid.appendChild(button);
            button.addEventListener('click', () => {
                if (selected || submitting || !socket || !socket.connected) return;
                const matches = draft.filter(item => item === rank).length;
                const next = draft.filter(item => item !== rank);
                for (let index = 0; index < (matches + 1) % 3; index++) next.push(rank);
                if (next.length > count || next.filter(item => winning.has(item)).length > 3) return;
                draft = next;
                draftTouched = true;
                socket.emit('game_action', {room_code: activeRoom, action: 'draft_starting', data: {ranks: draft}});
                paint();
            });
        });
        layer.querySelector('#starting-hand-confirm').addEventListener('click', () => submit('select_starting', {ranks: draft}));
        layer.querySelector('#starting-hand-skip').addEventListener('click', () => submit('skip_starting', {}));
        setInterval(paint, 500);
        return layer;
    }

    function submit(action, data) {
        if (!socket || !socket.connected || selected || submitting) return;
        submitting = true;
        selectionError = '';
        paint();
        socket.timeout(5000).emit('game_action', {room_code: activeRoom, action, data}, (error, reply) => {
            if (selected) return;
            if (!error && reply?.ok) {
                selected = true;
                submitting = false;
                paint();
                return;
            }
            if (error) {
                selectionError = 'Checking your selection with the game...';
                socket.emit('reconnect_to_room', {room_code: activeRoom, live_arena: arenaMode});
                setTimeout(() => {
                    if (submitting && !selected) {
                        submitting = false;
                        selectionError = 'Selection was not confirmed. Please try again.';
                        paint();
                    }
                }, 6000);
            } else {
                submitting = false;
                selectionError = reply?.error || 'Selection was not accepted. Please try again.';
            }
            paint();
        });
    }

    function paint() {
        if (!layer || layer.hidden) return;
        const remaining = deadline ? Math.max(0, Math.ceil((Date.parse(deadline) - Date.now()) / 1000)) : null;
        const timeExpired = remaining === 0;
        layer.querySelector('#starting-hand-count').textContent = count;
        const timer = layer.querySelector('#starting-hand-countdown');
        timer.textContent = remaining === null ? 'Waiting for setup timer' : selected
            ? `Game starts in ${remaining}s` : `${remaining}s to choose`;
        timer.classList.toggle('urgent', remaining !== null && remaining <= 10);
        layer.querySelector('#starting-hand-status').textContent = selected
            ? 'Your cards are confirmed. Waiting for the other player…'
            : submitting ? 'Confirming your cards…'
            : timeExpired ? 'Time is up. Ref Mvelo is completing the hands…'
            : selectionError || `${draft.length} of ${count} selected`;
        layer.querySelectorAll('[data-rank]').forEach(button => {
            const quantity = draft.filter(item => item === button.dataset.rank).length;
            button.textContent = button.dataset.rank + (quantity ? ` ×${quantity}` : '');
            button.setAttribute('aria-pressed', quantity ? 'true' : 'false');
            button.disabled = selected || submitting || timeExpired;
        });
        layer.querySelector('#starting-hand-confirm').disabled = selected || submitting || timeExpired || draft.length !== count;
        layer.querySelector('#starting-hand-skip').disabled = selected || submitting || timeExpired;
    }

    function showOfficial(event, room, state) {
        if (!event || !room) return;
        const key = `${room}:${event.id}`;
        // A newly eligible claimant must not spend their claim window closing
        // the other player's penalty modal.
        if (event.offender !== seat && state.phase === 'CLAIM' && state.claim_eligible === seat) {
            lastOfficialKey = key;
            window.gameOfficial?.close();
            return;
        }
        if (key === lastOfficialKey) return;
        lastOfficialKey = key;
        const opponentPenalty = {
            wrong_defense: 'One card added to their hand. They must defend again.',
            wrong_claim: 'One card added to their hand. Their turn continues.',
            missed_claim: 'Their win is forfeited. You take the next turn.',
            attack_draw: 'One card added to their hand. You take the next attack.',
        };
        const opponentOffended = event.offender !== seat;
        window.gameOfficial?.show({
            title: opponentOffended ? 'Ref Mvelo: opponent penalized'
                : event.code === 'missed_claim' ? 'Missed win claim' : 'Ref Mvelo’s judgement',
            message: event.message,
            penalty: opponentOffended ? (opponentPenalty[event.code] || event.penalty) : event.penalty,
        });
    }

    function ensureClaimButton(arena) {
        const id = arena ? 'arena-claim-win' : 'game-claim-win';
        let button = document.getElementById(id);
        if (!button) {
            button = document.createElement('button');
            button.type = 'button';
            button.id = id;
            button.className = 'advanced-claim-button';
            button.textContent = 'Claim win';
            button.hidden = true;
            document.documentElement.appendChild(button);
            button.addEventListener('click', () => {
                if (!socket || !socket.connected || button.disabled) return;
                button.disabled = true;
                pendingClaim = true;
                paintClaim();
                const request = {room_code: activeRoom, action: 'claim', data: {}};
                if (claimToken) request.live_turn_token = claimToken;
                socket.timeout(5000).emit('game_action', request, (error, reply) => {
                    pendingClaim = false;
                    if (error || (reply && reply.error)) button.disabled = false;
                    paintClaim();
                });
            });
        }
        claimButton = button;
        return button;
    }

    function sync({state, player, playerSeat, room, turnDeadline, gameSocket, arena = false}) {
        socket = gameSocket;
        arenaMode = arena;
        if (room !== activeRoom || playerSeat !== seat) {
            activeRoom = room;
            seat = playerSeat;
            draft = [];
            draftTouched = false;
            selected = false;
            submitting = false;
            selectionError = '';
            lastOfficialKey = null;
            pendingClaim = false;
        }
        if (!state || state.game_level !== 2 || seat == null || !room) {
            if (layer) layer.hidden = true;
            if (claimButton) claimButton.hidden = true;
            if (claimIndicator) claimIndicator.hidden = true;
            if (claimFrame) claimFrame.hidden = true;
            claimState = null;
            return;
        }
        ensureClaimIndicator();
        claimState = state;
        const deadlineSource = turnDeadline && !/(?:Z|[+-]\d\d:\d\d)$/i.test(turnDeadline)
            ? turnDeadline + 'Z' : turnDeadline;
        responseDeadline = deadlineSource ? Date.parse(deadlineSource) : null;
        const claimSource = state.claim_deadline && !/(?:Z|[+-]\d\d:\d\d)$/i.test(state.claim_deadline)
            ? state.claim_deadline + 'Z' : state.claim_deadline;
        claimDeadline = claimSource ? Date.parse(claimSource) : null;
        showOfficial(state.official_event, room, state);
        const modal = ensureModal();
        const setup = state.phase === 'SETUP';
        modal.hidden = !setup;
        if (setup) {
            count = state.starting_card_count || 6;
            deadline = turnDeadline && !/[zZ]|[+-]\d\d:\d\d$/.test(turnDeadline) ? turnDeadline + 'Z' : turnDeadline;
            const serverDraft = arena ? player?.starting_draft : state.starting_draft;
            if (!draftTouched && Array.isArray(serverDraft)) draft = serverDraft.slice();
            if (arena ? Boolean(player?.starting_selected) : Boolean(state.starting_selected?.[seat])) {
                selected = true;
                submitting = false;
                selectionError = '';
            }
            paint();
        }
        const button = ensureClaimButton(arena);
        if (button) {
            const claimWindowOpen = !state.claim_submitted && (
                (state.phase === 'DEFENSE' && state.attacker === seat
                    && claimDeadline && claimDeadline > Date.now())
                || (state.phase === 'CLAIM' && state.turn_actor === seat
                    && responseDeadline && responseDeadline > Date.now())
            );
            const canClaim = claimWindowOpen && (!arena || Boolean(player?.can_claim));
            claimToken = arena ? player?.claim_token : null;
            button.classList.toggle('claim-ready', Boolean(canClaim));
            button.hidden = !canClaim || setup || state.phase === 'GAME_OVER';
            button.disabled = button.hidden || !socket?.connected || state.claim_submitted || pendingClaim;
        }
        paintClaim();
    }

    window.advancedGameUI = {sync, clearClaimDisplay, claim() {
        if (claimButton && !claimButton.hidden && !claimButton.disabled) claimButton.click();
    }};
})();
