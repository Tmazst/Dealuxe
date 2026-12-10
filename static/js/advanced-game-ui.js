(function () {
    'use strict';

    const ranks = ['A', '2', '3', '4', '5', '6', '7', '8', '9', '10', 'J', 'Q', 'K'];
    const winning = new Set(['A', '2', '3']);
    let layer;
    let draft = [];
    let activeRoom = null;
    let seat = null;
    let deadline = null;
    let count = 6;
    let selected = false;
    let socket;
    let claimButton;
    let claimToken = null;
    let lastOfficialKey = null;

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
            <p class="starting-hand-status" id="starting-hand-status" role="status"></p>
            <div class="starting-hand-actions"><button type="button" id="starting-hand-confirm">Use these cards</button><button type="button" id="starting-hand-skip">Skip to game</button></div>
        </section>`;
        document.body.appendChild(layer);
        const grid = layer.querySelector('#starting-hand-ranks');
        ranks.forEach(rank => {
            const button = document.createElement('button');
            button.type = 'button';
            button.dataset.rank = rank;
            grid.appendChild(button);
            button.addEventListener('click', () => {
                if (selected || !socket || !socket.connected) return;
                const matches = draft.filter(item => item === rank).length;
                const next = draft.filter(item => item !== rank);
                for (let index = 0; index < (matches + 1) % 3; index++) next.push(rank);
                if (next.length > count || next.filter(item => winning.has(item)).length > 3) return;
                draft = next;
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
        if (!socket || !socket.connected || selected) return;
        selected = true;
        paint();
        socket.timeout(5000).emit('game_action', {room_code: activeRoom, action, data}, (error, reply) => {
            if (error || (reply && reply.error)) {
                selected = false;
                layer.querySelector('#starting-hand-status').textContent = reply && reply.error || 'Connection lost. Try again.';
                paint();
            }
        });
    }

    function paint() {
        if (!layer || layer.hidden) return;
        const remaining = deadline ? Math.max(0, Math.ceil((Date.parse(deadline) - Date.now()) / 1000)) : null;
        layer.querySelector('#starting-hand-count').textContent = count;
        layer.querySelector('#starting-hand-status').textContent = selected
            ? 'Waiting for the other player…'
            : `${draft.length} of ${count} selected${remaining === null ? '' : ` · ${remaining}s left`}`;
        layer.querySelectorAll('[data-rank]').forEach(button => {
            const quantity = draft.filter(item => item === button.dataset.rank).length;
            button.textContent = button.dataset.rank + (quantity ? ` ×${quantity}` : '');
            button.setAttribute('aria-pressed', quantity ? 'true' : 'false');
            button.disabled = selected;
        });
        layer.querySelector('#starting-hand-confirm').disabled = selected || draft.length !== count;
        layer.querySelector('#starting-hand-skip').disabled = selected;
    }

    function showOfficial(event, room) {
        if (!event || !room) return;
        const key = `${room}:${event.id}`;
        if (key === lastOfficialKey) return;
        lastOfficialKey = key;
        window.gameOfficial?.show({
            title: event.code === 'missed_claim' ? 'Missed win claim' : 'Ref Mvelo’s judgement',
            message: event.message,
            penalty: event.penalty,
        });
    }

    function ensureClaimButton(arena) {
        const target = arena ? document.getElementById('live-player-controls') : document.querySelector('.player-cards-box');
        if (!target) return null;
        const id = arena ? 'arena-claim-win' : 'game-claim-win';
        let button = document.getElementById(id);
        if (!button) {
            button = document.createElement('button');
            button.type = 'button';
            button.id = id;
            button.className = 'advanced-claim-button';
            button.textContent = 'Claim win';
            target.appendChild(button);
            button.addEventListener('click', () => {
                if (!socket || !socket.connected || button.disabled) return;
                button.disabled = true;
                const request = {room_code: activeRoom, action: 'claim', data: {}};
                if (claimToken) request.live_turn_token = claimToken;
                socket.timeout(5000).emit('game_action', request, (error, reply) => {
                    if (error || (reply && reply.error)) button.disabled = false;
                });
            });
        }
        claimButton = button;
        return button;
    }

    function sync({state, player, playerSeat, room, turnDeadline, gameSocket, arena = false}) {
        socket = gameSocket;
        if (room !== activeRoom || playerSeat !== seat) {
            activeRoom = room;
            seat = playerSeat;
            draft = [];
            selected = false;
            lastOfficialKey = null;
        }
        if (!state || state.game_level !== 2 || seat == null || !room) {
            if (layer) layer.hidden = true;
            if (claimButton) claimButton.hidden = true;
            return;
        }
        showOfficial(state.official_event, room);
        const modal = ensureModal();
        const setup = state.phase === 'SETUP';
        modal.hidden = !setup;
        if (setup) {
            count = state.starting_card_count || 6;
            deadline = turnDeadline && !/[zZ]|[+-]\d\d:\d\d$/.test(turnDeadline) ? turnDeadline + 'Z' : turnDeadline;
            const serverDraft = arena ? player?.starting_draft : state.starting_draft;
            if (!draft.length && Array.isArray(serverDraft)) draft = serverDraft.slice();
            selected = arena ? Boolean(player?.starting_selected) : Boolean(state.starting_selected?.[seat]);
            paint();
        }
        const button = ensureClaimButton(arena);
        if (button) {
            const eligible = state.claim_eligible === seat && !state.claim_submitted;
            const myTurn = state.turn_actor === seat && state.phase !== 'SETUP';
            const canClaim = arena ? Boolean(player?.can_claim) : (eligible || myTurn);
            claimToken = arena ? player?.claim_token : null;
            button.hidden = !canClaim || setup || state.phase === 'GAME_OVER';
            button.disabled = button.hidden || !socket?.connected;
        }
    }

    window.advancedGameUI = {sync, claim() {
        if (claimButton && !claimButton.hidden && !claimButton.disabled) claimButton.click();
    }};
})();
