// Homepage: the depth lines behind the title, the season course, rolling digits,
// the match scoreboard, the team and photo rows, and the bar at the foot of the
// screen. Every part works or stays hidden without this script.

(function () {
    'use strict';

    const device = matchMedia('(prefers-reduced-motion: reduce)');
    const still = () => device.matches || document.documentElement.getAttribute('data-motion') === 'reduce';
    const loadedAt = Date.now();

    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    // --- Rolling digits -------------------------------------------------------------
    // Each digit is a 0-9 column that slides to its value; readers get the plain number.
    function roll(box, value) {
        const text = String(value);
        if (box.dataset.value === text) return;
        box.dataset.value = text;
        if (box.querySelectorAll('i').length !== text.length) {
            box.replaceChildren(el('span', 'visually-hidden'), ...[...text].map(() => {
                const window_ = el('i');
                window_.setAttribute('aria-hidden', 'true');
                const reel = el('span');
                for (let d = 0; d < 10; d++) reel.append(el('u', '', d));
                window_.append(reel);
                return window_;
            }));
            void box.offsetWidth; // start from 0, so the first value rolls in too
        }
        box.firstChild.textContent = text;
        box.querySelectorAll('i > span').forEach((reel, n) => {
            reel.style.transform = `translateY(${-10 * Number(text[n])}%)`;
        });
    }

    // --- Countdowns -----------------------------------------------------------------
    // The server sends seconds to go, so the visitor's time zone never matters.
    const clocks = [...document.querySelectorAll('[data-clock]')];
    const dock = document.querySelector('[data-dock-clock]');
    const dockLab = document.querySelector('[data-dock-lab]');
    const labStatus = document.querySelector('.lab-status .status-text');
    const nextClock = document.querySelector('.clock-heading + [data-clock]') || clocks[0];
    const pad = n => String(n).padStart(2, '0');

    function left(clock) {
        const s = Math.max(0, Number(clock.dataset.clock) - Math.floor((Date.now() - loadedAt) / 1000));
        return { total: s, days: Math.floor(s / 86400), hours: Math.floor(s / 3600) % 24, minutes: Math.floor(s / 60) % 60, seconds: s % 60 };
    }

    function tick() {
        clocks.forEach(clock => {
            if (clock.closest('[hidden]') || clock.dataset.over) return;
            const t = left(clock);
            if (!t.total) {
                clock.dataset.over = '1';
                clock.replaceChildren(el('p', 'clock-now', 'Starting now'));
                return;
            }
            clock.querySelectorAll('[data-unit]').forEach(box => roll(box, pad(t[box.dataset.unit])));
        });
        if (dock && nextClock) {
            const t = left(nextClock);
            dock.textContent = t.days ? `${t.days}d ${t.hours}h` : `${t.hours}h ${pad(t.minutes)}m`;
        }
        if (dockLab && labStatus) {   // script.js keeps the lab's own line up to date
            dockLab.textContent = labStatus.textContent;
            dockLab.hidden = false;
        }
    }
    tick();
    setInterval(tick, 1000);

    // --- The season course ------------------------------------------------------------
    (function initCourse() {
        const root = document.querySelector('[data-course]');
        if (!root) return;
        const svg = root.querySelector('svg');
        const nav = root.querySelector('[data-stops]');
        const stops = [...nav.querySelectorAll('button')];
        const legs = [...root.querySelectorAll('.leg')];
        const progress = Number(root.dataset.progress);
        const SVG = 'http://www.w3.org/2000/svg';
        let at = Number(root.dataset.selected);
        let boat = null;   // 0-1 along the line
        let frame = 0;

        const wave = (x, w) => 95 + Math.sin(x / w * 7.4 + 0.6) * 46 + Math.sin(x / w * 15) * 14;
        const stopX = (n, w) => w / stops.length * n + 12;

        function shape(tag, attrs, parent = svg) {
            const node = document.createElementNS(SVG, tag);
            Object.entries(attrs).forEach(([k, v]) => node.setAttribute(k, v));
            parent.append(node);
            return node;
        }
        function line(from, to, w) {
            let d = '';
            for (let x = from; x <= to; x += 6) d += `${d ? 'L' : 'M'}${x.toFixed(1)} ${wave(x, w).toFixed(1)}`;
            return d;
        }

        let vessel;
        function place() {
            const w = svg.clientWidth;
            const x = boat * w;
            const lean = Math.atan2(wave(x + 4, w) - wave(x, w), 4) * 28.6;
            vessel.setAttribute('transform', `translate(${x.toFixed(1)} ${wave(x, w).toFixed(1)}) rotate(${lean.toFixed(1)})`);
        }
        function draw() {
            const w = svg.clientWidth;
            if (!w) return;
            svg.replaceChildren();
            const today = stopX(0, w) + (stopX(1, w) - stopX(0, w)) * progress;
            [-34, -17, 17, 34].forEach(y => shape('path', { class: 'depth', d: line(0, w, w), transform: `translate(0 ${y})` }));
            shape('path', { class: 'ahead', d: line(progress ? today : 0, w, w) });
            if (progress) shape('path', { class: 'sailed', d: line(0, today, w) });
            stops.forEach((stop, n) => shape('circle', { cx: stopX(n, w), cy: wave(stopX(n, w), w), r: 7, ...('done' in stop.dataset ? { class: 'done' } : {}) }));
            vessel = shape('g', {});
            shape('path', { class: 'hull', d: 'M-24-20H24Q18-7 10-6H-14Q-21-9-24-20Z' }, vessel);
            shape('path', { class: 'sail', d: 'M-1-24V-62Q24-46 22-24Z' }, vessel);
            shape('path', { class: 'hull', d: 'M-5-24V-54Q-19-40-20-24Z' }, vessel);
            if (!frame) boat = stopX(at, w) / w;
            place();
        }
        function sail() {
            cancelAnimationFrame(frame);
            const from = boat;
            const to = stopX(at, svg.clientWidth) / svg.clientWidth;
            if (still()) { frame = 0; boat = to; place(); return; }
            const start = performance.now();
            const step = now => {
                const k = Math.min(1, Math.max(0, (now - start) / 700));
                boat = from + (to - from) * (1 - (1 - k) ** 4);
                place();
                frame = k < 1 ? requestAnimationFrame(step) : 0;
            };
            frame = requestAnimationFrame(step);
        }

        nav.hidden = false;
        nav.addEventListener('click', e => {
            const stop = e.target.closest('button');
            if (!stop) return;
            at = stops.indexOf(stop);
            stops.forEach((s, n) => s.setAttribute('aria-pressed', String(n === at)));
            legs.forEach((leg, n) => { leg.hidden = n !== at; });
            tick();
            sail();
        });
        new ResizeObserver(draw).observe(svg);
    })();

    // --- Match scores and season records, from /api/matches ----------------------------
    const board = document.querySelector('[data-scores]');
    const records = [...document.querySelectorAll('[data-record]')];
    const count = (n, one, many) => `${n} ${n === 1 ? one : many}`;

    function showRecords(feed) {
        records.forEach(box => {
            const team = (feed.teams || []).find(t => t.page === box.dataset.record);
            if (!team || !team.played) return;
            box.textContent = [count(team.wins, 'win', 'wins'), count(team.losses, 'loss', 'losses'),
                team.ties ? count(team.ties, 'tie', 'ties') : ''].filter(Boolean).join(', ') + ' this season';
        });
    }

    function showScores(feed) {
        const scored = e => e.matches.filter(m => m.played && m.ours.length);
        const event = (feed.events || []).filter(e => scored(e).length)
            .sort((a, b) => new Date(b.start || 0) - new Date(a.start || 0))[0];
        if (!event) return;
        const matches = scored(event).sort((a, b) => new Date(b.time || 0) - new Date(a.time || 0));
        const numbers = [...new Set(matches.flatMap(m => m.ours.map(o => o.number)))].sort();
        const pick = board.querySelector('[data-pick]');
        const games = board.querySelector('[data-games]');
        const what = board.querySelector('[data-what]');
        const RESULT = { win: 'Won', loss: 'Lost', tie: 'Tied' };
        const mine = (m, team) => m.ours.find(o => o.number === team);
        const label = m => (m.elimination && m.round) || m.name.replace('#', '');

        function view(m, team) {
            const us = mine(m, team).color;
            const them = us === 'red' ? 'blue' : 'red';
            return { us: m[us], them: m[them], colors: [us, them] };
        }
        function show(m, team) {
            const v = view(m, team);
            [['us', v.us, v.them, v.colors[0]], ['them', v.them, v.us, v.colors[1]]].forEach(([side, mineSide, other, color]) => {
                const box = board.querySelector(`[data-side="${side}"]`);
                box.classList.toggle('is-behind', mineSide.score < other.score);
                roll(box.querySelector('.roll'), mineSide.score);
                box.querySelector('p').replaceChildren(mineSide.teams.map(t => t.number).join(' and '),
                    el('small', '', `${color[0].toUpperCase()}${color.slice(1)} alliance`));
            });
            const gap = Math.abs(v.us.score - v.them.score);
            const verb = gap ? `${v.us.score > v.them.score ? 'won' : 'lost'} by ${gap}` : 'tied';
            const time = m.time ? new Date(m.time).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', timeZone: 'America/New_York' }) : '';
            const name = m.elimination && m.round ? `the ${m.round.toLowerCase()}` : label(m);
            what.replaceChildren(el('strong', '', `${team} ${verb}`), ` in ${name}${time ? `, ${time}` : ''}${m.field ? ` on the ${m.field} field` : ''}`);
        }
        function choose(team) {
            [...pick.children].forEach(b => b.setAttribute('aria-pressed', String(b.textContent === team)));
            const list = matches.filter(m => mine(m, team));
            const first = list.find(m => mine(m, team).result === 'win') || list[0];
            const rows = list.map(m => {
                const v = view(m, team);
                const row = el('button', '', label(m));
                row.type = 'button';
                row.setAttribute('aria-pressed', String(m === first));
                row.append(el('span', '', `${v.us.score} to ${v.them.score}`), el('span', '', RESULT[mine(m, team).result] || ''));
                row.addEventListener('click', () => {
                    rows.forEach(r => r.setAttribute('aria-pressed', String(r === row)));
                    show(m, team);
                });
                return row;
            });
            games.replaceChildren(...rows);
            games.scrollTop = 0;
            show(first, team);
        }

        pick.replaceChildren(...numbers.map(number => {
            const tab = el('button', '', number);
            tab.type = 'button';
            tab.addEventListener('click', () => choose(number));
            return tab;
        }));
        const day = event.start ? new Date(event.start).toLocaleDateString('en-US', { month: 'long', day: 'numeric', timeZone: 'America/New_York' }) : '';
        board.querySelector('[data-scores-event]').textContent = [event.name, day].filter(Boolean).join(', ');
        board.hidden = false;
        choose(numbers[0]);
    }

    if (board || records.length) {
        fetch('/api/matches', { credentials: 'same-origin', headers: { Accept: 'application/json' } })
            .then(r => (r.ok ? r.json() : null))
            .then(feed => {
                if (!feed) return;
                showRecords(feed);
                if (board) showScores(feed);
            })
            .catch(() => { /* no results: the scoreboard stays hidden */ });
    }

    // --- Sideways rows ------------------------------------------------------------------
    document.querySelectorAll('[data-row]').forEach(row => {
        const track = row.querySelector('[data-track]');
        const arrows = row.querySelector('[data-arrows]');
        const fits = () => { arrows.hidden = track.scrollWidth <= track.clientWidth + 1; };
        new ResizeObserver(fits).observe(track);
        track.addEventListener('load', fits, true);   // photos set the width as they arrive
        arrows.addEventListener('click', e => {
            const button = e.target.closest('button');
            if (!button) return;
            const step = track.children[0].offsetWidth + parseFloat(getComputedStyle(track).columnGap || 0);
            track.scrollBy({ left: Number(button.dataset.step) * step, behavior: still() ? 'auto' : 'smooth' });
        });
    });

    // --- Depth lines behind the title: a slow sea that swells under the pointer -----------
    (function initSea() {
        const hero = document.querySelector('[data-sea]');
        const canvas = hero && hero.querySelector('canvas');
        const pen = canvas && canvas.getContext('2d');
        if (!pen) return;
        const CELL = 15;
        let W = 0, H = 0, last = 0, frame = 0, seen = true;
        let target = null, x0 = -999, y0 = -999;

        function draw(time) {
            const cols = Math.ceil(W / CELL) + 1;
            const rows = Math.ceil(H / CELL) + 1;
            const t = time / 9000;
            const f = new Float32Array((cols + 1) * (rows + 1));
            for (let j = 0, k = 0; j <= rows; j++) for (let i = 0; i <= cols; i++, k++) {
                const x = i * CELL, y = j * CELL;
                f[k] = Math.sin(x * 0.0042 + t) + Math.sin(y * 0.0061 - t * 0.8 + x * 0.0019) + Math.sin((x + y) * 0.0033 + t * 0.6) * 0.8
                    + 1.1 * Math.exp(-((x - x0) ** 2 + (y - y0) ** 2) / 26000);
            }
            pen.clearRect(0, 0, W, H);
            pen.lineWidth = 1.25;
            pen.strokeStyle = '#ffffff30';
            pen.beginPath();
            // Marching squares: for each depth, join where the line crosses a cell's edges.
            for (let depth = -2.2; depth < 3.6; depth += 0.42) for (let j = 0; j < rows; j++) for (let i = 0; i < cols; i++) {
                const k = j * (cols + 1) + i;
                const a = f[k] - depth, b = f[k + 1] - depth, c = f[k + cols + 1] - depth, d = f[k + cols + 2] - depth;
                const x = i * CELL, y = j * CELL, p = [];
                if (a * b < 0) p.push(x + CELL * a / (a - b), y);
                if (b * d < 0) p.push(x + CELL, y + CELL * b / (b - d));
                if (c * d < 0) p.push(x + CELL * c / (c - d), y + CELL);
                if (a * c < 0) p.push(x, y + CELL * a / (a - c));
                for (let n = 0; n + 3 < p.length; n += 4) { pen.moveTo(p[n], p[n + 1]); pen.lineTo(p[n + 2], p[n + 3]); }
            }
            pen.stroke();
        }
        function loop(time) {
            frame = 0;
            if (!seen || document.hidden || still()) return;
            if (time - last > 32) {
                last = time;
                if (target) { x0 += (target[0] - x0) * 0.08; y0 += (target[1] - y0) * 0.08; }
                draw(time);
            }
            wake();
        }
        function wake() { if (!frame) frame = requestAnimationFrame(loop); }

        new ResizeObserver(() => {
            const ratio = Math.min(2, devicePixelRatio || 1);
            W = hero.clientWidth;
            H = hero.clientHeight;
            canvas.width = W * ratio;
            canvas.height = H * ratio;
            pen.setTransform(ratio, 0, 0, ratio, 0, 0);
            draw(last);
        }).observe(hero);
        hero.addEventListener('pointermove', e => {
            const box = hero.getBoundingClientRect();
            const point = [e.clientX - box.left, e.clientY - box.top];
            if (!target) [x0, y0] = point;
            target = point;
        });
        new IntersectionObserver(entries => { seen = entries[0].isIntersecting; wake(); }).observe(hero);
        document.addEventListener('visibilitychange', wake);
        device.addEventListener('change', wake);
        wake();
    })();
})();
