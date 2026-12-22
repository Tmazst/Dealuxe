(function () {
    'use strict';

    const rank = card => card.slice(0, -1);
    const cardValue = card => ({A:1, J:11, Q:12, K:13}[rank(card)] ?? Number(rank(card)));
    const padButtons = {14:'left', 15:'right', 0:'select', 2:'play', 3:'play', 1:'clear', 5:'draw', 4:'claim'};
    const keys = {ArrowLeft:'left', ArrowRight:'right', ' ':'select', Enter:'play', Escape:'clear', r:'draw', c:'claim'};

    window.createLiveArenaPlayer = function ({root, socket, refresh, applySelections}) {
        const panel = document.getElementById('live-player-controls');
        const status = document.getElementById('live-player-status');
        const drawPileButton = document.getElementById('live-draw-tap');
        const touch = window.matchMedia('(pointer:coarse), (hover:none)');
        const touchEnabled = () => !!root.dataset.platformArenaRoom || touch.matches;
        const buttons = Object.fromEntries(Array.from(panel.querySelectorAll('button'), button =>
            [button.dataset.liveInput, button]));
        let payload = null;
        let view = null;
        let room = null;
        let joinReady = false;
        let joining = false;
        let joinAttempt = 0;
        let cursor = 0;
        let cursorTimer = null;
        let selected = [];
        let selectedOption = null;
        let pending = null;
        let notice = '';
        let frame = null;
        let pads = new Map();

        function canPlay() {
            return Boolean(socket?.connected && joinReady && view?.turn_token && !pending);
        }

        function choices() {
            if (!view) return [];
            const options = view.hand.map((card, index) => ({card, index, label:card}))
                .filter(option => !view.penalty_locked_indices?.includes(option.index));
            if (!view.turn_token) return options;
            if (view.can_draw) options.push({action:'draw', data:{}, label:'Draw a card'});
            if (payload.phase === 'RULE_8' && payload.trail_value != null) {
                if (view.hand.some(card => cardValue(card) === payload.trail_value)) {
                    options.push({action:'rule8_crash', data:{crash:true}, label:'Crash the Trail'});
                }
                options.push({action:'rule8_crash', data:{crash:false}, label:'Let the Trail pass'});
            }
            return options;
        }

        function selectedMove() {
            if (selectedOption) return selectedOption;
            if (payload.phase === 'ATTACK' && selected.length === 1) {
                return {action:'attack', data:{index:selected[0]}};
            }
            if (payload.phase === 'DEFENSE' && selected.length >= 2) {
                return {action:'defend', data:{card_indices:selected.slice()}};
            }
            if (payload.phase === 'RULE_8' && payload.trail_value == null && selected.length === 1) {
                return {action:'rule8_drop', data:{value:cardValue(view.hand[selected[0]])}};
            }
            return null;
        }

        function updateDrawPile() {
            drawPileButton.hidden = !touchEnabled() || !view?.can_draw;
            drawPileButton.disabled = drawPileButton.hidden || !canPlay();
        }

        function paint() {
            updateDrawPile();
            if (!view) return;
            const options = choices();
            const choice = options[cursor];
            const focus = choice ? ' · ' + choice.label : '';
            const selection = selectedOption?.label
                || selected.map(index => view.hand[index]).join(' + ');
            let hint = 'Your move' + focus;
            if (payload.status === 'paused') hint = 'Match paused' + focus;
            else if (!socket?.connected || !joinReady) hint = 'Connecting to the match…' + focus;
            else if (payload.phase === 'SETUP') hint = 'Choose your starting cards';
            else if (view.can_claim && !view.turn_token) hint = 'Claim your win before your opponent responds';
            else if (view.can_claim && payload.phase === 'CLAIM') hint = 'Claim your win now';
            else if (!view.turn_token) hint = 'Opponent’s turn' + focus;
            else if (pending) hint = 'Submitting move…';
            const message = notice || hint + (selection ? ' · Selected: ' + selection : '');
            if (status.textContent !== message) status.textContent = message;

            buttons.left.disabled = buttons.right.disabled = options.length < 2;
            buttons.select.disabled = !canPlay() || !choice;
            buttons.play.disabled = !canPlay() || !selectedMove();
            applySelections(view.seat);
        }

        function select() {
            const choice = choices()[cursor];
            if (!choice) return;
            const {phase, trail_value: trailValue} = payload;
            if (choice.action) {
                selected = [];
                selectedOption = selectedOption?.label === choice.label ? null : choice;
            } else {
                let index = choice.index;
                const value = cardValue(choice.card);
                if (phase === 'ATTACK' && value < 4) {
                    notice = 'Choose a card from 4 to King to attack.';
                    return;
                }
                if (phase === 'RULE_8') {
                    if (trailValue != null || value > 3) {
                        notice = trailValue == null ? 'Choose an Ace, 2 or 3 to trail.' : 'Browse to a Trail response.';
                        return;
                    }
                    // The existing Trail action chooses the first card of that rank.
                    index = view.hand.findIndex(card => cardValue(card) === value);
                    cursor = index;
                }
                selectedOption = null;
                if (selected.includes(index)) selected = selected.filter(card => card !== index);
                else if (phase !== 'DEFENSE') selected = [index];
                else if (selected.length < 3) selected = [...selected, index];
                else notice = 'You can defend with up to three cards.';
            }
            publishSelection();
        }

        function publishSelection() {
            if (socket?.connected && joinReady) {
                socket.volatile.emit('live_card_selection', {room_code:room, positions:selected});
            }
        }

        function hideCursor() {
            clearTimeout(cursorTimer);
            cursorTimer = null;
        }

        function showCursor() {
            hideCursor();
            cursorTimer = setTimeout(() => {
                cursorTimer = null;
                paint();
            }, 2500);
        }

        function submit(move) {
            if (!move) {
                notice = payload.phase === 'DEFENSE' ? 'Select two or three cards to defend.' : 'Select a card or action first.';
                return;
            }
            const request = {room_code:room, live_turn_token:view.turn_token, action:move.action, data:move.data};
            pending = request;
            socket.timeout(5000).emit('game_action', request, async (error, result) => {
                if (pending !== request) return;
                notice = error ? 'Move confirmation timed out. Checking the table…'
                    : result?.error || (result?.ok ? '' : 'The move could not be confirmed.');
                await refresh();
                if (pending !== request) return;
                pending = null;
                paint();
            });
        }

        function input(action) {
            if (!view || document.hidden) return false;
            if (action === 'claim') {
                if (!view.can_claim) return false;
                window.advancedGameUI?.claim();
                return true;
            }
            const total = choices().length;
            if (action === 'left' || action === 'right') {
                if (!total) return false;
                notice = '';
                cursor = (cursor + (action === 'left' ? -1 : 1) + total) % total;
                showCursor();
            } else {
                if (!canPlay()) return false;
                notice = '';
                if (action === 'select') {
                    select();
                    showCursor();
                }
                if (action === 'play') submit(selectedMove());
                if (action === 'draw' && view.can_draw) submit({action:'draw', data:{}});
                if (action === 'clear') {
                    hideCursor();
                    selected = [];
                    selectedOption = null;
                    publishSelection();
                }
            }
            paint();
            return true;
        }

        function pollGamepads() {
            const current = new Map();
            let gamepads;
            try { gamepads = navigator.getGamepads(); }
            catch (_) { frame = null; return; }
            for (const pad of gamepads) {
                if (!pad || pad.mapping !== 'standard') continue;
                const previous = pads.get(pad.index);
                const active = new Set();
                for (const [index, action] of Object.entries(padButtons)) {
                    if (pad.buttons[index]?.pressed) active.add(action);
                }
                if (pad.axes[0] < -0.55) active.add('left');
                if (pad.axes[0] > 0.55) active.add('right');
                if (previous && document.hasFocus()) {
                    for (const action of active) if (!previous.has(action)) input(action);
                }
                current.set(pad.index, active);
            }
            pads = current;
            frame = requestAnimationFrame(pollGamepads);
        }

        function join() {
            if (!room || !socket?.connected || joinReady || joining) return;
            joining = true;
            const attempt = ++joinAttempt;
            socket.timeout(5000).emit('reconnect_to_room', {room_code:room, live_arena:true}, (error, result) => {
                if (attempt !== joinAttempt) return;
                joining = false;
                joinReady = !error && result?.ok === true;
                paint();
            });
        }

        function sync(next) {
            const nextView = next?.player || null;
            const nextRoom = nextView ? next.room_code : null;
            if (room !== nextRoom) {
                hideCursor();
                if (room && socket?.connected) socket.emit('leave_live_player', {room_code:room});
                room = nextRoom;
                joinAttempt++;
                joining = joinReady = false;
                pending = null;
                cursor = 0;
            }
            if (view?.turn_token !== nextView?.turn_token || view?.seat !== nextView?.seat) {
                hideCursor();
                selected = [];
                selectedOption = null;
                notice = '';
            }
            view = nextView;
            payload = next;
            cursor = Math.min(cursor, Math.max(0, choices().length - 1));
            panel.hidden = !view;
            root.classList.toggle('has-live-player', Boolean(view));
            if (view && frame === null && navigator.getGamepads) frame = requestAnimationFrame(pollGamepads);
            if (!view && frame !== null) {
                cancelAnimationFrame(frame);
                frame = null;
                pads = new Map();
            }
            join();
            paint();
        }

        document.addEventListener('keydown', event => {
            if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey || event.isComposing
                    || event.target.closest?.('input, textarea, select, [contenteditable], a, button:not([data-live-input])')) return;
            const action = keys[event.key === 'R' ? 'r' : event.key === 'C' ? 'c' : event.key];
            if (!action || (event.repeat && action !== 'left' && action !== 'right')) return;
            if (input(action)) event.preventDefault();
        });
        panel.addEventListener('click', event => {
            const button = event.target.closest('[data-live-input]');
            if (touchEnabled() && button) input(button.dataset.liveInput);
        });
        drawPileButton.addEventListener('click', () => {
            if (touchEnabled() && !drawPileButton.disabled) input('draw');
        });
        touch.addEventListener?.('change', updateDrawPile);
        socket?.on('disconnect', () => {
            joinAttempt++;
            joining = joinReady = false;
            pending = null;
            paint();
        });
        window.addEventListener('blur', () => {
            pads.clear();
            hideCursor();
            paint();
        });

        return {
            sync,
            selectCard(index) {
                const choice = choices().findIndex(option => option.index === index);
                if (choice < 0 || !canPlay()) return false;
                cursor = choice;
                return input('select');
            },
            get view() { return view; },
            get selection() { return selected; },
            get focusedCard() { return cursorTimer === null ? null : choices()[cursor]?.index; },
        };
    };
}());
