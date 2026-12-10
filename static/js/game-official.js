(function () {
    'use strict';

    let backdrop;
    let previousFocus;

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
                <button class="game-official-done" type="button">Close</button>
            </section>`;
        backdrop.addEventListener('click', event => {
            if (event.target === backdrop || event.target.closest('.game-official-close, .game-official-done')) {
                close();
            }
        });
        document.documentElement.appendChild(backdrop);
        return backdrop;
    }

    function close() {
        if (!backdrop || backdrop.hidden) return;
        backdrop.hidden = true;
        if (previousFocus && typeof previousFocus.focus === 'function') previousFocus.focus();
        previousFocus = null;
    }

    function show({title = 'Judgement', message = '', penalty = ''} = {}) {
        const layer = ensureModal();
        if (layer.hidden) previousFocus = document.activeElement;
        layer.querySelector('#game-official-title').textContent = title;
        layer.querySelector('#game-official-message').textContent = message;
        const penaltyElement = layer.querySelector('#game-official-penalty');
        penaltyElement.textContent = penalty;
        penaltyElement.hidden = !penalty;
        layer.hidden = false;
        layer.querySelector('.game-official-close').focus();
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

    window.gameOfficial = {show, close};
})();
