// Donate page: a level's "Sponsor at this level" link preselects that level in
// the inquiry form below. The link's own #sponsor jump does the scrolling.
document.addEventListener('click', e => {
    const pick = e.target.closest('[data-tier]');
    if (!pick) return;
    const select = document.getElementById('sponsor-level');
    if (!select) return;
    const option = Array.from(select.options).find(o => o.value === pick.dataset.tier);
    if (!option) return;
    select.value = option.value;
    select.dispatchEvent(new Event('change', { bubbles: true }));
    if (window.prefersReducedMotion()) return;
    // The level is stamped where it was picked, and nods again in the form below.
    const spring = 'cubic-bezier(0.34, 1.4, 0.64, 1)';
    const card = pick.closest('.dn-tier');
    card?.animate([{ scale: 1 }, { scale: 0.96, rotate: '-1.2deg' }, { scale: 1 }], { duration: 280, easing: spring });
    select.closest('.form-group')?.animate(
        [{ translate: '0 0' }, { translate: '12px 0' }, { translate: '0 0' }],
        { duration: 400, delay: 450, easing: spring });
});
