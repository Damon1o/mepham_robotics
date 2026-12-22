// Homepage: the season course with its countdown, and the match scoreboard with
// rolling digits. Without this script the next event still shows, and the
// scoreboard stays hidden.

(function () {
    'use strict';

    const still = () => window.prefersReducedMotion();
    const SPRING = 'cubic-bezier(0.34, 1.4, 0.64, 1)';
    const OUT = 'cubic-bezier(0.25, 1, 0.5, 1)';
    const loadedAt = Date.now();

    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    // What a press just brought up slides into place like a slip of paper.
    function slip(node) {
        if (still()) return;
        node.animate([{ translate: '0 10px', opacity: 0 }, { translate: '0 0', opacity: 1 }], { duration: 280, easing: OUT });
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
        let hull;            // inside the vessel, so a rock never fights its place on the line
        let pointed = -1;    // the stop under the pointer or the keyboard

        const buoys = () => [...svg.querySelectorAll('circle')];
        function point(n) {
            pointed = n;
            buoys().forEach((c, i) => c.classList.toggle('is-pointed', i === n));
        }
        function rock() {
            if (still() || hull.getAnimations().length) return;
            hull.animate({ rotate: ['0deg', '-14deg', '8deg', '0deg'], translate: ['0 0', '0 -12px', '0 2px', '0 0'] },
                { duration: 700, easing: OUT });
        }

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
            hull = shape('g', { class: 'boat' }, vessel);
            shape('path', { class: 'hull', d: 'M-24-20H24Q18-7 10-6H-14Q-21-9-24-20Z' }, hull);
            shape('path', { class: 'sail', d: 'M-1-24V-62Q24-46 22-24Z' }, hull);
            shape('path', { class: 'hull', d: 'M-5-24V-54Q-19-40-20-24Z' }, hull);
            point(pointed);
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
                if (!frame) rock();   // made port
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
            slip(legs[at]);
            sail();
        });

        stops.forEach((stop, n) => {
            stop.addEventListener('pointerenter', () => point(n));
            stop.addEventListener('pointerleave', () => point(-1));
            stop.addEventListener('focus', () => point(n));
            stop.addEventListener('blur', () => point(-1));
        });
        // The chart itself answers too: the boat rocks, a buoy swells and picks its stop.
        svg.addEventListener('pointerover', e => {
            if (e.target.closest('.boat')) rock();
            const n = buoys().indexOf(e.target);
            if (n >= 0) point(n);
        });
        svg.addEventListener('pointerout', e => { if (e.target.matches('circle')) point(-1); });
        svg.addEventListener('click', e => {
            if (e.target.closest('.boat')) rock();
            const n = buoys().indexOf(e.target);
            if (n >= 0) stops[n].click();
        });
        new ResizeObserver(draw).observe(svg);
    })();

    // --- Match scores, from /api/matches ----------------------------
    const board = document.querySelector('[data-scores]');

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
                    slip(what);
                    if (!still()) row.animate([{ scale: 0.96 }, { scale: 1 }], { duration: 280, easing: SPRING });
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
            tab.addEventListener('click', () => {
                choose(number);
                slip(games);
                slip(what);
            });
            return tab;
        }));
        const day = event.start ? new Date(event.start).toLocaleDateString('en-US', { month: 'long', day: 'numeric', timeZone: 'America/New_York' }) : '';
        board.querySelector('[data-scores-event]').textContent = [event.name, day].filter(Boolean).join(', ');
        board.hidden = false;
        choose(numbers[0]);
    }

    if (board) {
        fetch('/api/matches', { credentials: 'same-origin', headers: { Accept: 'application/json' } })
            .then(r => (r.ok ? r.json() : null))
            .then(feed => { if (feed) showScores(feed); })
            .catch(() => { /* no results: the scoreboard stays hidden */ });
    }

    // --- Loops rest off screen ------------------------------------------------------
    // The two strips sit next to each other, so only the one showing more of itself runs.
    (function restOffScreen() {
        const gallery = document.querySelector('.photo-carousel-section');
        const sponsors = document.querySelector('.sponsor-strip');
        const parts = [document.querySelector('.hero-image'), document.querySelector('.voyage'), gallery, sponsors].filter(Boolean);
        const seen = new Map();
        const watch = new IntersectionObserver(entries => {
            entries.forEach(e => seen.set(e.target, e.isIntersecting ? e.intersectionRatio : 0));
            parts.forEach(part => {
                let resting = !seen.get(part);
                if (part === gallery) resting = resting || seen.get(sponsors) > seen.get(gallery);
                if (part === sponsors) resting = resting || seen.get(gallery) >= seen.get(sponsors);
                part.classList.toggle('is-offscreen', resting);
            });
        }, { threshold: [0, 0.2, 0.4, 0.6, 0.8, 1] });
        parts.forEach(part => watch.observe(part));
    })();

    // --- Sponsor strip: the same speed at any width ----------------------------------
    (function paceSponsors() {
        const track = document.querySelector('.sponsor-strip-track');
        if (!track) return;
        const PX_PER_SECOND = 55;
        new ResizeObserver(() => {
            const slide = track.getAnimations()[0];
            if (!slide) return;   // motion reduced: the list stands still
            const half = (track.scrollWidth + parseFloat(getComputedStyle(track).columnGap || 0)) / 2;
            const before = slide.effect.getComputedTiming().duration;
            const done = ((slide.currentTime || 0) % before) / before;
            track.style.setProperty('--strip-time', `${(half / PX_PER_SECOND).toFixed(2)}s`);
            slide.currentTime = done * slide.effect.getComputedTiming().duration;
        }).observe(track);
        // Logos loading one by one would widen the track mid-slide, so fetch them all on approach.
        const near = new IntersectionObserver(([entry]) => {
            if (!entry.isIntersecting) return;
            track.querySelectorAll('img').forEach(img => { img.loading = 'eager'; });
            near.disconnect();
        }, { rootMargin: '600px' });
        near.observe(track);
        // Tabbing to a sponsor scrolls the window to it; undo that once focus leaves.
        track.addEventListener('focusout', e => {
            if (!track.contains(e.relatedTarget)) track.parentElement.scrollLeft = 0;
        });
    })();

    // --- Photo strip: drag, flick and arrow keys --------------------------------------
    // Moves the strip's own CSS loop by setting its time, so it carries on from wherever
    // it is let go and never shows an end. With motion reduced there is no loop and the
    // strip is scrolled by hand as before.
    (function dragPhotos() {
        const box = document.querySelector('.carousel-container');
        if (!box) return;
        const track = box.querySelector('.carousel-track');
        let slide = null;
        let frame = 0;
        let last = 0;       // pointer x
        let at = 0;         // when it was there
        let speed = 0;      // px per ms
        let held = false;

        function grab() {
            cancelAnimationFrame(frame);
            slide = still() ? null : track.getAnimations()[0];
            if (slide) box.classList.add('is-dragging');
            return slide;
        }
        function move(px) {
            const length = slide.effect.getComputedTiming().duration;
            const half = (track.scrollWidth + parseFloat(getComputedStyle(track).columnGap || 0)) / 2;
            const time = (slide.currentTime || 0) - px / half * length;
            slide.currentTime = ((time % length) + length) % length;
        }
        const letGo = () => box.classList.remove('is-dragging');
        function coast(before) {
            frame = requestAnimationFrame(now => {
                const dt = Math.min(50, Math.max(0, now - before));
                move(speed * dt);
                speed *= Math.exp(-dt / 260);
                if (Math.abs(speed) > 0.04) coast(now);
                else letGo();
            });
        }

        box.addEventListener('pointerdown', e => {
            if (e.button || !grab()) return;
            held = true;
            last = e.clientX;
            at = e.timeStamp;
            speed = 0;
            box.setPointerCapture(e.pointerId);
        });
        box.addEventListener('pointermove', e => {
            if (!held) return;
            const dx = e.clientX - last;
            speed = dx / Math.max(8, e.timeStamp - at);
            last = e.clientX;
            at = e.timeStamp;
            move(dx);
        });
        const release = e => {
            if (!held) return;
            held = false;
            if (e.timeStamp - at > 80) speed = 0;   // held still before letting go
            speed = Math.max(-3, Math.min(3, speed));
            if (speed) coast(performance.now());
            else letGo();
        };
        box.addEventListener('pointerup', release);
        box.addEventListener('pointercancel', release);
        box.addEventListener('dragstart', e => e.preventDefault());
        // A press must not leave the strip focused, which would hold it still once let go.
        box.addEventListener('mousedown', e => e.preventDefault());
        box.addEventListener('keydown', e => {
            const way = { ArrowLeft: 1, ArrowRight: -1 }[e.key];
            if (!way || !grab()) return;
            e.preventDefault();
            const item = track.firstElementChild;
            speed = way * (item.offsetWidth + 32) / 260;   // coasts about one photo
            coast(performance.now());
        });
    })();
})();
