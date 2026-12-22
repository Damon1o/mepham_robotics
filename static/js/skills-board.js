/* ============================================
   SKILLS LEADERBOARD (Member Hub)
   The world skills standings from /api/skills-leaderboard, searched and
   filtered here in the browser. Rows are drawn a page at a time: a season
   holds thousands of teams.
   ============================================ */
(function initSkillsBoard() {
    'use strict';
    const root = document.querySelector('[data-board]');
    if (!root || !root.querySelector('[data-board-rows]')) return;

    const PAGE = 100;
    // Row layout from the server: [rank, number, name, organization, region, country, score, programming, driver]
    const RANK = 0, NUMBER = 1, NAME = 2, ORG = 3, REGION = 4, COUNTRY = 5, SCORE = 6, PROG = 7, DRIVER = 8;

    const ours = JSON.parse(document.getElementById('lb-ours')?.textContent || '{}');
    const teamUrl = root.dataset.teamUrl || '';
    const $ = sel => root.querySelector(sel);
    const els = {
        q: $('[data-board-q]'),
        season: $('[data-board-season]'),
        region: $('[data-board-region]'),
        grades: root.querySelectorAll('[data-grade]'),
        oursOnly: $('[data-ours-only]'),
        status: $('[data-board-status]'),
        wrap: $('[data-board-wrap]'),
        rows: $('[data-board-rows]'),
        more: $('[data-board-more]'),
        updated: $('[data-board-updated]'),
        oursBox: $('[data-board-ours]'),
        oursList: $('[data-board-ours-list]'),
    };

    const state = { grade: els.grades[0]?.dataset.grade || 'High School', oursOnly: false, shown: PAGE };
    const loaded = new Map();
    let board = null;
    let request = 0;
    // Set by a filter the visitor picked; the next full draw shows what came in.
    let picked = false;
    let filling = false;

    // The first rows of a new list slide in, so it is clear the table changed.
    function enter(rows) {
        if (window.prefersReducedMotion && window.prefersReducedMotion()) return;
        Array.from(rows).slice(0, 7).forEach((row, i) => {
            if (row.animate) row.animate(
                [{ translate: '-10px 0', opacity: 0.2 }, { translate: '0 0', opacity: 1 }],
                { duration: 220, delay: i * 30, easing: 'cubic-bezier(0.25, 1, 0.5, 1)', fill: 'backwards' });
        });
    }
    const fmt = new Intl.NumberFormat();

    function h(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text != null) node.textContent = String(text);
        return node;
    }

    function isOurs(row) {
        return Object.prototype.hasOwnProperty.call(ours, row[NUMBER].toUpperCase());
    }

    function teamLink(row) {
        const number = row[NUMBER];
        const a = h('a', 'lb-number', number);
        if (isOurs(row)) {
            a.href = teamUrl.replace('TEAM', encodeURIComponent(ours[number.toUpperCase()]));
        } else {
            a.href = `https://events.vex.com/teams/V5RC/${encodeURIComponent(number)}`;
            a.target = '_blank';
            a.rel = 'noopener';
        }
        return a;
    }

    function relative(iso) {
        const then = iso ? new Date(iso) : null;
        if (!then || isNaN(then)) return '';
        const minutes = Math.round((Date.now() - then) / 60000);
        if (minutes < 1) return 'just now';
        if (minutes < 60) return `${minutes} min ago`;
        const hours = Math.round(minutes / 60);
        return hours < 24 ? `${hours} h ago` : then.toLocaleDateString();
    }

    function setStatus(text) {
        els.status.textContent = text;
        els.status.hidden = !text;
    }

    // --- Filtering ------------------------------------------------------------------------

    function words() {
        return (els.q.value || '').toLowerCase().split(/\s+/).filter(Boolean);
    }

    function matches(row, terms) {
        if (!terms.length) return true;
        const text = `${row[NUMBER]} ${row[NAME]} ${row[ORG]} ${row[REGION]} ${row[COUNTRY]}`.toLowerCase();
        return terms.every(t => text.includes(t));
    }

    function visibleRows() {
        const region = els.region.value;
        const terms = words();
        const out = [];
        let place = 0;
        for (const row of board.rows) {
            if (region && row[REGION] !== region) continue;
            place += 1;
            if (state.oursOnly && !isOurs(row)) continue;
            if (!matches(row, terms)) continue;
            out.push({ row, place });
        }
        return out;
    }

    // --- Drawing --------------------------------------------------------------------------

    function scoreCell(row, top) {
        const td = h('td', 'lb-score');
        td.append(h('strong', null, row[SCORE]));
        const bar = h('span', 'lb-meter');
        bar.setAttribute('aria-hidden', 'true');
        bar.style.setProperty('--lb-w', `${top ? Math.round((row[SCORE] / top) * 100) : 0}%`);
        const total = row[PROG] + row[DRIVER] || 1;
        bar.style.setProperty('--lb-prog', `${Math.round((row[PROG] / total) * 100)}%`);
        td.append(bar);
        return td;
    }

    function drawRow({ row, place }, top, region) {
        const tr = h('tr', isOurs(row) ? 'is-ours' : '');
        const rank = h('td', 'lb-rank');
        const big = h('strong', row[RANK] <= 3 ? 'is-podium' : '', row[RANK]);
        rank.append(big);
        if (region) rank.append(h('small', null, `#${place} in region`));
        tr.append(rank);

        const team = h('th', 'lb-team');
        team.scope = 'row';
        team.append(teamLink(row));
        if (row[NAME]) team.append(h('span', 'lb-name', row[NAME]));
        if (row[ORG]) team.append(h('small', 'lb-org', row[ORG]));
        tr.append(team);

        const where = h('td', 'lb-where', row[REGION] || row[COUNTRY] || '—');
        if (row[COUNTRY] && row[REGION] && row[COUNTRY] !== row[REGION]) where.append(h('small', null, row[COUNTRY]));
        tr.append(where);
        tr.append(scoreCell(row, top));
        tr.append(h('td', 'lb-num', row[PROG]), h('td', 'lb-num', row[DRIVER]));
        return tr;
    }

    function drawOurs() {
        const mine = board.rows.filter(isOurs);
        els.oursBox.hidden = !Object.keys(ours).length;
        els.oursList.replaceChildren();
        if (!mine.length) {
            els.oursList.append(h('li', 'lb-ours-empty', 'None of our teams has a skills score this season yet.'));
            return;
        }
        const total = board.rows.length;
        mine.forEach(row => {
            const li = h('li', 'lb-ours-card');
            li.append(h('span', 'lb-ours-rank', `#${fmt.format(row[RANK])}`));
            const body = h('span', 'lb-ours-body');
            body.append(teamLink(row));
            const pct = Math.max(1, Math.ceil((row[RANK] / total) * 100));
            body.append(h('small', null, `${row[SCORE]} points · top ${pct}% of ${fmt.format(total)}`));
            li.append(body);
            els.oursList.append(li);
        });
    }

    function draw() {
        const region = els.region.value;
        const list = visibleRows();
        const top = board.rows.length ? board.rows[0][SCORE] : 0;
        els.rows.replaceChildren(...list.slice(0, state.shown).map(item => drawRow(item, top, region)));
        els.wrap.hidden = !list.length;
        const left = list.length - state.shown;
        els.more.hidden = left <= 0;
        els.more.textContent = `Show ${Math.min(PAGE, left)} more`;

        if (!board.rows.length) {
            setStatus('No skills scores yet for this season and grade.');
        } else if (!list.length) {
            setStatus(state.oursOnly ? 'None of our teams matches.' : `No team matches “${els.q.value.trim()}”.`);
        } else {
            const where = region ? ` in ${region}` : '';
            setStatus(`Showing ${fmt.format(Math.min(state.shown, list.length))} of ${fmt.format(list.length)} teams${where}`);
        }
    }

    function fillRegions() {
        const keep = els.region.value;
        const regions = [...new Set(board.rows.map(r => r[REGION]).filter(Boolean))].sort((a, b) => a.localeCompare(b));
        els.region.replaceChildren(new Option('All regions', ''), ...regions.map(r => new Option(r, r)));
        els.region.value = regions.includes(keep) ? keep : '';
        filling = true;
        els.region.dispatchEvent(new Event('change', { bubbles: true }));
        filling = false;
    }

    // --- Loading --------------------------------------------------------------------------

    function load() {
        const key = `${els.season.value}|${state.grade}`;
        const mine = ++request;
        const ready = data => {
            if (mine !== request) return;
            board = data;
            state.shown = PAGE;
            fillRegions();
            drawOurs();
            draw();
            if (picked) enter(els.rows.children);
            picked = false;
            els.updated.textContent = data.fetched_at
                ? ` · updated ${relative(data.fetched_at)}${data.stale ? ' (RobotEvents is not answering, so this may be out of date)' : ''}`
                : '';
        };
        if (loaded.has(key)) return ready(loaded.get(key));

        setStatus('Loading the standings…');
        root.setAttribute('aria-busy', 'true');
        const url = `${root.dataset.api}?season=${encodeURIComponent(els.season.value)}&grade=${encodeURIComponent(state.grade)}`;
        fetch(url, { headers: { Accept: 'application/json' } })
            .then(r => (r.status === 200 ? r.json() : null))
            .then(data => {
                if (mine !== request) return;
                if (!data || !Array.isArray(data.rows)) {
                    board = null;
                    els.wrap.hidden = true;
                    els.more.hidden = true;
                    setStatus('RobotEvents is not answering right now. Try again in a few minutes.');
                    return;
                }
                loaded.set(key, data);
                ready(data);
            })
            .catch(() => {
                if (mine === request) setStatus('Could not load the standings. Check your connection and try again.');
            })
            .finally(() => root.removeAttribute('aria-busy'));
    }

    // --- Wiring ---------------------------------------------------------------------------

    let typing = 0;
    els.q.addEventListener('input', () => {
        clearTimeout(typing);
        typing = setTimeout(() => {
            if (!board) return;
            state.shown = PAGE;
            draw();
        }, 120);
    });

    els.grades.forEach(chip => chip.addEventListener('click', () => {
        if (state.grade === chip.dataset.grade) return;
        state.grade = chip.dataset.grade;
        picked = true;
        els.grades.forEach(c => {
            c.classList.toggle('is-on', c === chip);
            c.setAttribute('aria-pressed', String(c === chip));
        });
        load();
    }));

    els.oursOnly.addEventListener('click', () => {
        state.oursOnly = !state.oursOnly;
        els.oursOnly.classList.toggle('is-on', state.oursOnly);
        els.oursOnly.setAttribute('aria-pressed', String(state.oursOnly));
        if (!board) return;
        state.shown = PAGE;
        draw();
        enter(els.rows.children);
    });

    els.season.addEventListener('change', () => {
        picked = true;
        load();
    });
    els.region.addEventListener('change', () => {
        if (!board) return;
        state.shown = PAGE;
        draw();
        // Refilling the list after a load fires this too; load() handles that one.
        if (!filling) enter(els.rows.children);
    });

    els.more.addEventListener('click', () => {
        const before = state.shown;
        state.shown += PAGE;
        draw();
        enter(Array.from(els.rows.children).slice(before));
    });

    document.addEventListener('keydown', event => {
        if (event.key !== '/' || event.ctrlKey || event.metaKey || event.altKey) return;
        const target = event.target;
        if (target.closest && target.closest('input, textarea, select, [contenteditable="true"]')) return;
        event.preventDefault();
        els.q.focus();
    });

    if (!Object.keys(ours).length) els.oursOnly.hidden = true;
    load();
})();
