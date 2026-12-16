(function () {
    'use strict';

    let backdrop;
    let previousFocus;
    let afterClose = null;
    let confirmOnly = false;
    let confirmHandler = null;
    let rollNoticeShowing = false;
    let rollNoticeConfirmed = false;
    let rollNoticeDismissedRoom = null;

    function playRefereeSound() {
        if (typeof window.playOfficialCue === 'function') {
            window.playOfficialCue();
            return;
        }
        const Audio = window.AudioContext || window.webkitAudioContext;
        if (!Audio) return;
        try {
            const context = new Audio();
            const play = () => {
                const now = context.currentTime;
                for (const [from, to, offset, duration] of [[760, 1140, 0, 0.16], [980, 740, 0.21, 0.19]]) {
                    const start = now + offset;
                    const stop = start + duration;
                    const tone = context.createOscillator();
                    const volume = context.createGain();
                    tone.type = 'sine';
                    tone.frequency.setValueAtTime(from, start);
                    tone.frequency.exponentialRampToValueAtTime(to, stop);
                    volume.gain.setValueAtTime(0.001, start);
                    volume.gain.exponentialRampToValueAtTime(0.09, start + 0.01);
                    volume.gain.exponentialRampToValueAtTime(0.001, stop);
                    tone.connect(volume);
                    volume.connect(context.destination);
                    tone.start(start);
                    tone.stop(stop);
                }
                setTimeout(() => context.close(), 650);
            };
            if (context.state === 'running') play();
            else context.resume().then(play).catch(() => context.close());
        } catch (_) { /* The ruling remains visible if audio is unavailable. */ }
    }

    function ensureModal() {
        if (backdrop) return backdrop;
        backdrop = document.createElement('div');
        backdrop.className = 'game-official-backdrop';
        backdrop.hidden = true;
        backdrop.innerHTML = `
            <section class="game-official-dialog" role="dialog" aria-modal="true" aria-labelledby="game-official-title" aria-describedby="game-official-message">
                <button class="game-official-close" type="button" aria-label="Close Ref Mvelo's judgement">&times;</button>
                <img class="game-official-portrait" src="/static/images/ref-mvelo.webp" alt="Ref Mvelo, game official">
                <p class="game-official-eyebrow">Game official · Ref Mvelo</p>
                <h2 id="game-official-title">Judgement</h2>
                <p id="game-official-message"></p>
                <p class="game-official-penalty" id="game-official-penalty" hidden></p>
                <button class="game-official-later" type="button" hidden>Remind me next game</button>
                <button class="game-official-done" type="button">Close</button>
            </section>`;
        backdrop.addEventListener('click', event => {
            if (confirmOnly) {
                if (event.target.closest('.game-official-done') && confirmHandler) confirmHandler(close);
                else if (event.target === backdrop || event.target.closest('.game-official-close, .game-official-later')) close();
            } else if (event.target === backdrop || event.target.closest('.game-official-close, .game-official-done')) {
                close();
            }
        });
        document.documentElement.appendChild(backdrop);
        return backdrop;
    }

    function close() {
        if (!backdrop || backdrop.hidden) return;
        backdrop.hidden = true;
        confirmOnly = false;
        confirmHandler = null;
        if (previousFocus && typeof previousFocus.focus === 'function') previousFocus.focus();
        previousFocus = null;
        const callback = afterClose;
        afterClose = null;
        if (typeof callback === 'function') callback();
    }

    function show({title = 'Judgement', message = '', penalty = '', onClose = null,
                   requireConfirmation = false, confirmLabel = 'Close', onConfirm = null,
                   isRollNotice = false} = {}) {
        if (!isRollNotice && rollNoticeShowing && backdrop && !backdrop.hidden) close();
        const layer = ensureModal();
        if (layer.hidden) previousFocus = document.activeElement;
        layer.querySelector('#game-official-title').textContent = title;
        layer.querySelector('#game-official-message').textContent = message;
        const penaltyElement = layer.querySelector('#game-official-penalty');
        penaltyElement.textContent = penalty;
        penaltyElement.hidden = !penalty;
        layer.hidden = false;
        afterClose = onClose;
        confirmOnly = requireConfirmation;
        confirmHandler = onConfirm;
        layer.querySelector('.game-official-close').hidden = false;
        layer.querySelector('.game-official-close').setAttribute('aria-label',
            requireConfirmation ? 'Dismiss this game notice' : "Close Ref Mvelo's judgement");
        layer.querySelector('.game-official-done').textContent = confirmLabel;
        layer.querySelector('.game-official-later').hidden = !requireConfirmation;
        layer.querySelector(requireConfirmation ? '.game-official-done' : '.game-official-close').focus();
        playRefereeSound();
    }

    function showRollNotice({state, socket, player, room} = {}) {
        if (!state || !socket || !player || state.game_over || state.phase === 'SETUP'
                || !['ATTACK', 'DEFENSE', 'CLAIM', 'RULE_8'].includes(state.phase)) return;
        if (player.roll_notice_acknowledged || rollNoticeConfirmed || rollNoticeShowing
                || !room || rollNoticeDismissedRoom === room) return;
        if (backdrop && !backdrop.hidden) return;
        rollNoticeShowing = true;
        show({
            title: 'Ref Mvelo: New Roll game rule',
            message: 'If an offline defender does not answer an attack before their turn timer ends, I will offer the attacker Roll game. If accepted, the defender has three minutes to defend or draw. A valid response cancels the roll; reconnecting alone does not. Otherwise, the attacker wins by no-show. Existing win and claim rules are decided first.',
            requireConfirmation: true,
            confirmLabel: 'I understand',
            isRollNotice: true,
            onClose: () => { rollNoticeShowing = false; if (!rollNoticeConfirmed) rollNoticeDismissedRoom = room; },
            onConfirm: done => {
                const button = backdrop.querySelector('.game-official-done');
                button.disabled = true;
                let settled = false;
                const timeout = setTimeout(() => {
                    if (settled) return;
                    settled = true;
                    if (!rollNoticeShowing || backdrop.hidden || !confirmOnly) return;
                    button.disabled = false;
                    backdrop.querySelector('#game-official-message').textContent = 'Could not save your confirmation. Check your connection and try again.';
                }, 5000);
                socket.emit('acknowledge_roll_notice', {}, reply => {
                    if (settled) return;
                    settled = true;
                    clearTimeout(timeout);
                    button.disabled = false;
                    if (reply && reply.ok) {
                        rollNoticeConfirmed = true;
                        if (rollNoticeShowing && !backdrop.hidden && confirmOnly) done();
                    } else if (rollNoticeShowing && !backdrop.hidden && confirmOnly) {
                        backdrop.querySelector('#game-official-message').textContent = 'Could not save your confirmation. Please try again.';
                    }
                });
            },
        });
    }

    document.addEventListener('keydown', event => {
        if (!backdrop || backdrop.hidden) return;
        if (event.key === 'Escape') close();
        if (event.key === 'Tab') {
            const first = backdrop.querySelector('.game-official-close');
            const last = backdrop.querySelector('.game-official-done');
            if (event.shiftKey && document.activeElement === first) {
                event.preventDefault();
                last.focus();
            } else if (!event.shiftKey && document.activeElement === last) {
                event.preventDefault();
                first.focus();
            }
        }
    });

    window.gameOfficial = {show, close, showRollNotice};
})();
