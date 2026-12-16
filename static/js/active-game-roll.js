(function () {
    'use strict';
    let panel, timer, latest;

    function ensurePanel() {
        if (panel) return panel;
        panel = document.createElement('section');
        panel.className = 'active-roll-panel';
        panel.hidden = true;
        panel.setAttribute('role', 'status');
        panel.innerHTML = '<div class="active-roll-card"><h2>Roll game?</h2><p class="active-roll-message"></p><p class="active-roll-clock" aria-live="off"></p><div class="active-roll-actions"><button type="button" data-roll="accept">Roll game</button><button type="button" data-roll="decline">Continue game</button></div></div>';
        panel.addEventListener('click', function (event) {
            const button = event.target.closest('[data-roll]');
            if (!button || !latest || !latest.gameSocket) return;
            button.disabled = true;
            latest.gameSocket.emit('active_roll_decision', {
                room_code: latest.room, accept: button.dataset.roll === 'accept'
            }, function (reply) {
                button.disabled = false;
                if (reply && reply.error) {
                    panel.querySelector('.active-roll-message').textContent = reply.error;
                }
            });
        });
        document.body.appendChild(panel);
        return panel;
    }

    function render() {
        const element = ensurePanel();
        const roll = latest && latest.state && latest.state.active_roll;
        const live = latest && latest.state && !latest.state.game_over && roll;
        element.hidden = !live;
        if (!live) return;
        const requester = latest.playerSeat === roll.requester_seat;
        const seconds = Math.max(0, Math.ceil((Date.parse(roll.deadline) - Date.now()) / 1000));
        element.classList.toggle('is-offer', roll.status === 'offered' && requester);
        element.classList.toggle('is-banner', roll.status !== 'offered' || !requester);
        element.setAttribute('role', roll.status === 'offered' && requester ? 'dialog' : 'status');
        if (roll.status === 'offered' && requester) element.setAttribute('aria-modal', 'true');
        else element.removeAttribute('aria-modal');
        element.querySelector('h2').textContent = roll.status === 'offered' ?
            (requester ? 'Roll game?' : 'Roll offer') : 'Game roll in progress';
        element.querySelector('.active-roll-message').textContent = roll.status === 'offered' ?
            (requester ? 'Your opponent missed the defense turn. Start a three-minute response period?' :
                'Your opponent can offer a game roll. You can still defend or draw.') :
            'The defender has three minutes to defend or draw. Reconnecting alone does not stop the roll.';
        element.querySelector('.active-roll-clock').textContent = seconds + ' seconds remaining';
        element.querySelector('.active-roll-actions').hidden = roll.status !== 'offered' || !requester;
    }

    window.activeGameRollUI = {
        sync: function (options) {
            latest = options || null;
            render();
            if (!timer) timer = window.setInterval(render, 500);
        },
        hide: function () { latest = null; render(); }
    };
}());
