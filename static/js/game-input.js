(function () {
    'use strict';

    const CARD_SELECTOR = '#player-cards .card.player-card';
    const DEAD_ZONE = 0.55;
    const nativeControlSelector = 'input, textarea, select, button, a, [contenteditable="true"]';
    let cursorIndex = null;
    let trailIndex = null;
    let gamepadFrame = null;
    const previousPads = new Map();

    function status(message) {
        const node = document.getElementById('game-input-status');
        if (node) node.textContent = message;
    }

    function isUsable(element) {
        if (!element || element.hidden || element.disabled) return false;
        if (element.classList.contains('disabled') || element.getAttribute('aria-disabled') === 'true') return false;
        if (element.closest('[hidden]')) return false;
        const style = window.getComputedStyle ? window.getComputedStyle(element) : null;
        return !style || (style.display !== 'none' && style.visibility !== 'hidden');
    }

    function cards() {
        return Array.from(document.querySelectorAll(CARD_SELECTOR)).filter(isUsable);
    }

    function trailActions() {
        const controls = document.getElementById('trail-controls');
        if (!controls || controls.hidden) return [];
        return Array.from(controls.querySelectorAll('button')).filter(isUsable);
    }

    function attackConfirmation() {
        const button = document.getElementById('attack-confirm-proceed');
        return isUsable(button) ? button : null;
    }

    function clearCursor() {
        document.querySelectorAll('.controller-focused').forEach(element => {
            element.classList.remove('controller-focused');
        });
    }

    function focusElement(element) {
        if (!element) return;
        clearCursor();
        element.classList.add('controller-focused');
        if (typeof element.focus === 'function') {
            try { element.focus({preventScroll: true}); }
            catch (_) { element.focus(); }
        }
        if (typeof element.scrollIntoView === 'function') {
            element.scrollIntoView({behavior: 'smooth', block: 'nearest', inline: 'center'});
        }
    }

    function moveCursor(direction) {
        const confirm = attackConfirmation();
        if (confirm) {
            focusElement(confirm);
            return true;
        }

        const actions = trailActions();
        if (actions.length) {
            trailIndex = trailIndex === null
                ? (direction > 0 ? 0 : actions.length - 1)
                : (trailIndex + direction + actions.length) % actions.length;
            focusElement(actions[trailIndex]);
            return true;
        }

        const hand = cards();
        if (!hand.length) return false;
        cursorIndex = cursorIndex === null
            ? (direction > 0 ? 0 : hand.length - 1)
            : (cursorIndex + direction + hand.length) % hand.length;
        focusElement(hand[cursorIndex]);
        return true;
    }

    function currentCard() {
        const hand = cards();
        if (!hand.length) return null;
        if (cursorIndex === null || cursorIndex >= hand.length) cursorIndex = 0;
        return hand[cursorIndex];
    }

    function selectCurrent() {
        const confirm = attackConfirmation();
        if (confirm) {
            confirm.click();
            return true;
        }
        const actions = trailActions();
        if (actions.length) {
            if (trailIndex === null || trailIndex >= actions.length) trailIndex = 0;
            actions[trailIndex].click();
            return true;
        }
        const card = currentCard();
        if (!card) return false;
        focusElement(card);
        card.click();
        return true;
    }

    function clickUsable(selector) {
        const element = document.querySelector(selector);
        if (!isUsable(element)) return false;
        element.click();
        return true;
    }

    function confirmPrimary() {
        return clickUsable('#attack-confirm-proceed')
            || clickUsable('#push-attack-btn')
            || clickUsable('#defend-confirm-btn')
            || selectCurrent();
    }

    function cancelSelection() {
        let changed = false;
        if (typeof lowerRaisedCard === 'function') {
            try {
                if (typeof raisedCardIndex !== 'undefined' && raisedCardIndex !== null) changed = true;
                lowerRaisedCard();
            } catch (_) { /* The game may not have started yet. */ }
        }
        if (typeof clearDefenseSelections === 'function') {
            try {
                if (typeof defenseSelected !== 'undefined' && defenseSelected.length) changed = true;
                clearDefenseSelections();
                if (typeof hideDefendButton === 'function') hideDefendButton();
                if (typeof publishLiveCardSelection === 'function') publishLiveCardSelection([]);
            } catch (_) { /* The game may not have started yet. */ }
        }
        return changed;
    }

    function gameOverlayIsOpen() {
        const dialog = document.querySelector('dialog[open]');
        if (dialog) return true;
        const rules = document.getElementById('rulesModalContainer');
        if (rules && rules.classList.contains('active')) return true;
        return Boolean(document.querySelector(
            '.game-over-modal-cont.show-game-over, '
            + '.lobby-modal-overlay.active, .login-modal-overlay.active, '
            + '.starting-hand-backdrop:not([hidden]), .game-official-backdrop:not([hidden])'
        ));
    }

    function shouldIgnoreKeyboard(event) {
        if (event.altKey || event.ctrlKey || event.metaKey) return true;
        const target = event.target;
        if (!target || !target.closest) return false;
        if (target.closest(CARD_SELECTOR)) return false;
        if (target.closest('#trail-actions, #attack-confirm-modal')) return false;
        return Boolean(target.closest(nativeControlSelector));
    }

    function textEntryIsActive() {
        const target = document.activeElement;
        return Boolean(target && target.closest
            && target.closest('input, textarea, select, [contenteditable="true"]'));
    }

    function handleKeyboard(event) {
        if (gameOverlayIsOpen() || shouldIgnoreKeyboard(event)) return;
        if (event.repeat && event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
        let handled = false;
        switch (event.key) {
            case 'ArrowLeft':
                handled = moveCursor(-1);
                break;
            case 'ArrowRight':
                handled = moveCursor(1);
                break;
            case ' ':
                // A focused card already owns Space in game.js. Avoid toggling twice.
                handled = event.target && event.target.closest && event.target.closest(CARD_SELECTOR)
                    ? false : selectCurrent();
                break;
            case 'Enter':
                // Once a focused card has been selected, Enter confirms its
                // attack/defense instead of toggling the card back off.
                handled = event.target && event.target.closest && event.target.closest(CARD_SELECTOR)
                    ? (clickUsable('#attack-confirm-proceed')
                        || clickUsable('#push-attack-btn')
                        || clickUsable('#defend-confirm-btn'))
                    : confirmPrimary();
                break;
            case 'a':
            case 'A':
                handled = clickUsable('#push-attack-btn');
                break;
            case 'd':
            case 'D':
                handled = clickUsable('#defend-confirm-btn');
                break;
            case 'r':
            case 'R':
                handled = clickUsable('#draw-button');
                break;
            case 'c':
            case 'C':
                handled = clickUsable('#game-claim-win');
                break;
            case 'Escape':
                handled = cancelSelection();
                break;
            default:
                break;
        }
        if (handled) {
            event.preventDefault();
            event.stopPropagation();
        }
    }

    function pressed(pad, previous, index) {
        return Boolean(pad.buttons[index] && pad.buttons[index].pressed
            && !(previous.buttons[index] && previous.buttons[index].pressed));
    }

    function handleGamepad(pad) {
        const previous = previousPads.get(pad.index) || {buttons: [], horizontal: 0};
        const horizontal = pad.axes[0] < -DEAD_ZONE ? -1 : (pad.axes[0] > DEAD_ZONE ? 1 : 0);
        const left = pressed(pad, previous, 14) || (horizontal === -1 && previous.horizontal !== -1);
        const right = pressed(pad, previous, 15) || (horizontal === 1 && previous.horizontal !== 1);

        if (!gameOverlayIsOpen() && !textEntryIsActive()) {
            if (left) moveCursor(-1);
            if (right) moveCursor(1);
            if (pressed(pad, previous, 0)) selectCurrent();       // A / Cross
            if (pressed(pad, previous, 2)) clickUsable('#push-attack-btn');  // X / Square
            if (pressed(pad, previous, 3)) clickUsable('#defend-confirm-btn'); // Y / Triangle
            if (pressed(pad, previous, 1)) cancelSelection();     // B / Circle
            if (pressed(pad, previous, 5)) clickUsable('#draw-button'); // RB / R1
            if (pressed(pad, previous, 4)) clickUsable('#game-claim-win'); // LB / L1
        }

        previousPads.set(pad.index, {
            buttons: pad.buttons.map(button => ({pressed: button.pressed})),
            horizontal
        });
    }

    function pollGamepads() {
        if (navigator.getGamepads) {
            Array.from(navigator.getGamepads()).filter(Boolean).forEach(handleGamepad);
        }
        gamepadFrame = window.requestAnimationFrame(pollGamepads);
    }

    function startGamepadPolling() {
        if (gamepadFrame !== null || !window.requestAnimationFrame) return;
        gamepadFrame = window.requestAnimationFrame(pollGamepads);
    }

    function connected(event) {
        status(`Controller connected: ${event.gamepad.id || 'Gamepad'}.`);
        startGamepadPolling();
    }

    function disconnected(event) {
        previousPads.delete(event.gamepad.index);
        const remaining = navigator.getGamepads
            ? Array.from(navigator.getGamepads()).filter(Boolean).length : 0;
        if (!remaining) status('Keyboard controls ready. Connect a controller at any time.');
    }

    // Capture lets Enter confirm a selected card before the card's legacy
    // key handler treats Enter as another selection click.
    document.addEventListener('keydown', handleKeyboard, true);
    document.addEventListener('click', event => {
        const hand = cards();
        const card = event.target.closest ? event.target.closest(CARD_SELECTOR) : null;
        const index = card ? hand.indexOf(card) : -1;
        if (index >= 0) cursorIndex = index;
    });
    window.addEventListener('gamepadconnected', connected);
    window.addEventListener('gamepaddisconnected', disconnected);

    if (navigator.getGamepads && Array.from(navigator.getGamepads()).some(Boolean)) {
        status('Controller connected.');
        startGamepadPolling();
    }

    // Small public surface for browser tests and future remapping settings.
    window.umshovaGameInput = {
        moveCursor,
        selectCurrent,
        confirmPrimary,
        cancelSelection
    };
}());
