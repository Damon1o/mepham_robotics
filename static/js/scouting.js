/* ============================================
   SCOUTING REPORT (team pages)
   Rank, record, WP/AP/SP and OPR/DPR/CCWM for each event the team played,
   from /api/team/<number>/scouting. The section stays hidden until there is
   something in it, and is removed when there isn't.
   ============================================ */
(function initScouting() {
    'use strict';
    const section = document.getElementById('scouting');
    if (!section) return;

    const dateFmt = new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric' });

    function field(name) {
        return section.querySelector(`[data-scout="${name}"]`);
    }

    function setText(name, value) {
        const el = field(name);
        if (el) el.textContent = value == null || value === '' ? '—' : String(value);
    }

    function signed(value) {
        if (value == null) return '—';
        return value > 0 ? `+${value}` : String(value);
    }

    function ordinal(n) {
        const s = ['th', 'st', 'nd', 'rd'];
        const v = n % 100;
        return n + (s[(v - 20) % 10] || s[v] || s[0]);
    }

    function cell(text, className) {
        const td = document.createElement('td');
        td.textContent = text == null || text === '' ? '—' : String(text);
        if (className) td.className = className;
        return td;
    }

    // A rating with its place among every team in the division under it.
    function rated(value, place, teams, display) {
        const td = cell(display(value), 'scout-rating');
        if (value != null && place && teams) {
            const small = document.createElement('small');
            small.textContent = `${ordinal(place)} of ${teams}`;
            if (place <= Math.max(3, Math.ceil(teams / 10))) td.classList.add('is-top');
            td.append(small);
        }
        return td;
    }

    function row(event) {
        const tr = document.createElement('tr');
        const name = document.createElement('th');
        name.scope = 'row';
        name.className = 'scout-event';
        const strong = document.createElement('strong');
        strong.textContent = event.name;
        name.append(strong);
        const bits = [];
        const start = event.start ? new Date(event.start) : null;
        if (start && !isNaN(start)) bits.push(dateFmt.format(start));
        if (event.division && event.division !== 'Division 1') bits.push(event.division);
        if (bits.length) {
            const meta = document.createElement('small');
            meta.textContent = bits.join(' · ');
            name.append(meta);
        }
        tr.append(name);

        const rank = cell(event.rank ? `#${event.rank}` : null, 'scout-rank');
        if (event.rank && event.rank <= 3) rank.classList.add('is-top');
        tr.append(rank);
        tr.append(cell(`${event.wins}-${event.losses}-${event.ties}`));
        tr.append(cell(event.wp), cell(event.ap), cell(event.sp));
        tr.append(rated(event.opr, event.opr_place, event.teams, v => v));
        tr.append(cell(event.dpr));
        const ccwm = rated(event.ccwm, event.ccwm_place, event.teams, signed);
        if (event.ccwm != null) ccwm.classList.add(event.ccwm >= 0 ? 'is-up' : 'is-down');
        tr.append(ccwm);
        tr.append(cell(event.high_score));
        return tr;
    }

    function fill(data) {
        const s = data.summary || {};
        setText('record', `${s.wins}-${s.losses}-${s.ties}`);
        setText('win_rate', s.win_rate == null ? '' : `${s.win_rate}% won`);
        setText('best_opr', s.best_opr);
        setText('avg_opr', s.avg_opr == null ? '' : `${s.avg_opr} average`);
        setText('avg_ccwm', signed(s.avg_ccwm));
        setText('avg_sp', s.avg_sp);
        setText('best_rank', s.best_rank ? `#${s.best_rank}` : null);
        const winRate = field('win_rate');
        if (winRate && !s.win_rate && s.win_rate !== 0) winRate.textContent = '';
        const avgOpr = field('avg_opr');
        if (avgOpr && s.avg_opr == null) avgOpr.textContent = '';

        const body = field('rows');
        body.replaceChildren(...data.events.map(row));
        const profile = field('profile');
        if (profile && data.profile_url) profile.href = data.profile_url;
        section.hidden = false;
    }

    fetch(section.dataset.scoutUrl, { headers: { Accept: 'application/json' } })
        .then(r => (r.status === 200 ? r.json() : null))
        .then(data => {
            if (data && data.events && data.events.length) fill(data);
            else section.remove();
        })
        .catch(() => section.remove());
})();
