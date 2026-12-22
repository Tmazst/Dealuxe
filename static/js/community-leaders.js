(function () {
    'use strict';
    for (const carousel of document.querySelectorAll('[data-leader-carousel]')) {
        const viewport = carousel.querySelector('[data-leader-viewport]');
        const track = carousel.querySelector('[data-leader-track]');
        const cards = [...track.querySelectorAll('[data-leader-card]')];
        const controls = carousel.querySelector('.leader-controls');
        const pause = carousel.querySelector('[data-leader-pause]');
        const motion = window.matchMedia('(prefers-reduced-motion: reduce)');
        let paused = motion.matches;
        let hovered = false;
        let visible = true;
        let cycle = 0;
        let offset = 0;
        let last = 0;

        function setPaused(value) {
            paused = value;
            offset = viewport.scrollLeft;
            pause.textContent = value ? 'Play' : 'Pause';
            pause.setAttribute('aria-pressed', String(value));
            pause.setAttribute('aria-label', value ? 'Resume automatic scrolling' : 'Pause automatic scrolling');
        }

        function updateLayout() {
            track.querySelectorAll('[data-leader-clone]').forEach(node => node.remove());
            cycle = 0;
            controls.hidden = track.scrollWidth <= viewport.clientWidth + 1;
            if (controls.hidden || cards.length < 2) return;
            for (const card of cards) {
                const clone = card.cloneNode(true);
                clone.dataset.leaderClone = '';
                clone.setAttribute('aria-hidden', 'true');
                track.append(clone);
            }
            const firstClone = track.querySelector('[data-leader-clone]');
            cycle = firstClone.offsetLeft - cards[0].offsetLeft;
            offset = cycle > 0 ? viewport.scrollLeft % cycle : 0;
            viewport.scrollLeft = offset;
        }

        function advance(direction) {
            setPaused(true);
            const step = cards[0]?.getBoundingClientRect().width + 12 || 0;
            if (!cycle || !step) return;
            const target = viewport.scrollLeft + direction * step;
            viewport.scrollLeft = (target + cycle) % cycle;
            offset = viewport.scrollLeft;
        }

        function tick(time) {
            const elapsed = last ? Math.min(time - last, 50) : 0;
            last = time;
            if (!paused && !hovered && visible && !document.hidden && cycle > 0) {
                offset = (offset + elapsed * .035) % cycle;
                viewport.scrollLeft = offset;
            }
            requestAnimationFrame(tick);
        }

        pause.addEventListener('click', () => setPaused(!paused));
        carousel.querySelector('[data-leader-prev]').addEventListener('click', () => advance(-1));
        carousel.querySelector('[data-leader-next]').addEventListener('click', () => advance(1));
        viewport.addEventListener('pointerenter', event => { if (event.pointerType === 'mouse') hovered = true; });
        viewport.addEventListener('pointerleave', () => { hovered = false; offset = viewport.scrollLeft; });
        viewport.addEventListener('pointerdown', () => setPaused(true));
        viewport.addEventListener('focusin', () => setPaused(true));
        viewport.addEventListener('wheel', () => setPaused(true), { passive: true });
        motion.addEventListener?.('change', event => setPaused(event.matches));
        track.addEventListener('error', event => {
            if (event.target.matches('[data-leader-avatar]')) event.target.hidden = true;
        }, true);
        for (const avatar of track.querySelectorAll('[data-leader-avatar]')) {
            if (avatar.complete && !avatar.naturalWidth) avatar.hidden = true;
        }
        if ('ResizeObserver' in window) new ResizeObserver(updateLayout).observe(viewport);
        if ('IntersectionObserver' in window) new IntersectionObserver(entries => {
            visible = entries[0].isIntersecting;
        }).observe(carousel);
        setPaused(paused);
        updateLayout();
        requestAnimationFrame(tick);
    }
}());
