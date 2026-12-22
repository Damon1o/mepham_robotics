// Achievements page: season chips over the competition log, and a Share button on
// each award. Without this file every season is listed and the buttons stay hidden.

(function () {
    'use strict';

    // Filtering slides what stays to its new place and brings in what returns, so the
    // eye can follow (FLIP). A click during a move starts from where things are now.
    function reflow(items, change) {
        const before = window.prefersReducedMotion() ? null
            : new Map(items.map(el => [el, el.getClientRects().length ? el.getBoundingClientRect() : null]));
        items.forEach(el => el.getAnimations().forEach(a => a instanceof CSSAnimation || a.cancel()));
        change();
        if (!before) return;
        items.forEach(el => {
            if (!el.getClientRects().length) return;
            const was = before.get(el);
            const now = el.getBoundingClientRect();
            if (now.bottom < 0 || now.top > window.innerHeight) return;
            if (was && was.left === now.left && was.top === now.top) return;
            el.animate(was
                ? [{ translate: `${was.left - now.left}px ${was.top - now.top}px` }, { translate: '0 0' }]
                : [{ opacity: 0, translate: '0 14px' }, { opacity: 1, translate: '0 0' }],
            { duration: 280, easing: 'cubic-bezier(0.25, 1, 0.5, 1)' });
        });
    }

    // --- Season filter ------------------------------------------------------------------

    function initSeasons() {
        const bar = document.querySelector('.ach-season-filter');
        if (!bar) return;
        const seasons = document.querySelectorAll('.ach-season[data-season]');
        bar.hidden = false;
        bar.addEventListener('click', e => {
            const chip = e.target.closest('[data-season]');
            if (!chip) return;
            const pick = chip.dataset.season;
            bar.querySelectorAll('[data-season]').forEach(c => {
                const on = c === chip;
                c.classList.toggle('is-on', on);
                c.setAttribute('aria-pressed', String(on));
            });
            // The chips stay under the pointer, even when the page gets shorter above the fold.
            const top = bar.getBoundingClientRect().top;
            reflow([...seasons], () => {
                seasons.forEach(s => { s.hidden = pick !== 'all' && s.dataset.season !== pick; });
                window.scrollBy({ top: bar.getBoundingClientRect().top - top, behavior: 'instant' });
            });
        });
    }

    // --- Share an award -----------------------------------------------------------------

    // The phone's share sheet where there is one; otherwise copy a link to the award.
    function initShare() {
        const canShare = typeof navigator.share === 'function';
        if (!canShare && !navigator.clipboard) return;
        document.querySelectorAll('.ach-share').forEach(b => { b.hidden = false; });
        const live = document.createElement('p');
        live.className = 'visually-hidden';
        live.setAttribute('aria-live', 'polite');
        document.body.append(live);
        document.addEventListener('click', e => {
            const button = e.target.closest('.ach-share');
            if (!button) return;
            const url = new URL(location.href);
            url.hash = button.dataset.share;
            const label = button.querySelector('span');
            if (canShare) {
                navigator.share({ title: document.title, text: button.dataset.shareText, url: url.href })
                    .catch(() => { /* closed the sheet */ });
                return;
            }
            navigator.clipboard.writeText(url.href).then(() => {
                label.textContent = 'Link copied';
                window.stampIn(button);
                live.textContent = 'Link to the award copied.';
                setTimeout(() => { label.textContent = 'Share'; }, 2000);
            }).catch(() => { /* permission denied */ });
        });
    }

    initSeasons();
    initShare();
})();
