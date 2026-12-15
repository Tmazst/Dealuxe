(function () {
    const ranks = new Map([['bronze', 'Bronze'], ['silver', 'Silver'], ['gold', 'Gold']]);
    const formatter = new Intl.NumberFormat('en', {maximumFractionDigits: 2});

    function medal(credit, showPoints = false) {
        const slug = credit?.credit_rank?.slug;
        const name = ranks.get(slug);
        if (!name) return null;

        const wrapper = document.createElement('span');
        const icon = document.createElement('span');
        const points = credit.credit_points;
        const showTotal = showPoints && Number.isFinite(points) && points >= 0;
        const label = showTotal ? `${formatter.format(points)} credits` : '';
        wrapper.className = 'player-credit';
        wrapper.title = `${name} rank`;
        wrapper.setAttribute('role', 'img');
        wrapper.setAttribute('aria-label', name + ' rank' + (label ? ', ' + label : ''));
        icon.className = 'player-credit-medal player-credit-medal--' + slug;
        icon.textContent = name[0];
        icon.setAttribute('aria-hidden', 'true');
        wrapper.append(icon);
        if (showTotal) {
            const count = document.createElement('span');
            count.className = 'player-credit-points';
            count.textContent = label;
            count.setAttribute('aria-hidden', 'true');
            wrapper.append(count);
        }
        return wrapper;
    }

    function set(target, credit, showPoints) {
        if (!target) return;
        const key = [credit?.credit_rank?.slug, showPoints ? credit?.credit_points : '', !!showPoints].join(':');
        if (target.dataset.creditKey === key) return;
        target.dataset.creditKey = key;
        const badge = medal(credit, showPoints);
        target.replaceChildren(...(badge ? [badge] : []));
    }

    window.PlayerCredit = {
        medal,
        set,
        // Only allowlisted names, rank classes, and a formatted number reach HTML.
        html: (credit, showPoints) => medal(credit, showPoints)?.outerHTML || '',
    };
}());
