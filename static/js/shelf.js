// The team bookshelf (homepage): one book per robot team per season, stood in a ring
// that turns slowly like a revolving bookcase. It stops while the pointer is over it or
// a book has focus, the arrows turn it a book at a time, and a book that gets keyboard
// focus turns round to the front.
//
// The script only places the books and sets the ring's angle; pages/index.css draws
// them. With motion reduced (device setting or My Account) it does nothing, and the
// books stay a plain shelf you can scroll along.
(function () {
    'use strict';

    var stage = document.querySelector('[data-shelf]');
    if (!stage) return;

    var reduced = (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches)
        || document.documentElement.getAttribute('data-motion') === 'reduce';
    var has3d = window.CSS && CSS.supports && CSS.supports('transform-style', 'preserve-3d');
    if (reduced || !has3d) return;

    var ring = stage.querySelector('[data-shelf-ring]');
    var controls = document.querySelector('[data-shelf-controls]');
    var MIN_BOOKS = 12;
    var SPEED = 0.005; // degrees per millisecond: a full turn in about 70 seconds

    // A short shelf is padded with plain books so the ring is never sparse. They carry
    // no label and are hidden from screen readers.
    var count = ring.children.length;
    for (var i = count; i < MIN_BOOKS; i++) {
        var blank = document.createElement('li');
        blank.className = 'shelf-book shelf-book--blank shelf-book--c' + (i % 5) + ' shelf-book--h' + ((i * 7) % 3);
        blank.setAttribute('aria-hidden', 'true');
        ring.appendChild(blank);
    }

    var books = Array.prototype.slice.call(ring.children);
    var step = 360 / books.length;
    stage.classList.add('is-revolving');
    var spine = books[0].offsetWidth || 60;
    var radius = Math.max(110, Math.round((spine + 3) * books.length / (2 * Math.PI)));
    stage.style.setProperty('--shelf-r', radius + 'px');
    books.forEach(function (book, index) {
        book.style.setProperty('--shelf-a', (index * step) + 'deg');
    });
    if (controls) controls.hidden = false;

    var turn = 0;
    var target = null;
    var hovering = false;
    var focused = false;
    var onScreen = true;
    var last = 0;

    function draw() {
        ring.style.transform = 'translateZ(' + (-radius) + 'px) rotateY(' + (-turn) + 'deg)';
        books.forEach(function (book, index) {
            var angle = (index * step - turn) * Math.PI / 180;
            // 1 facing the room, 0 at the back: books further round are in shadow.
            book.style.setProperty('--shelf-face', ((Math.cos(angle) + 1) / 2).toFixed(3));
        });
    }

    function frame(now) {
        var dt = last ? Math.min(now - last, 64) : 0;
        last = now;
        if (target !== null) {
            turn += (target - turn) * Math.min(1, dt / 120);
            if (Math.abs(target - turn) < 0.05) {
                turn = target;
                target = null;
            }
        } else if (!hovering && !focused) {
            turn += dt * SPEED;
        }
        draw();
        if (onScreen && !document.hidden) {
            requestAnimationFrame(frame);
        } else {
            last = 0;
            running = false;
        }
    }

    var running = false;
    function start() {
        if (running || !onScreen || document.hidden) return;
        running = true;
        last = 0;
        requestAnimationFrame(frame);
    }

    // The nearest way round to a book, so a turn never spins the long way.
    function bringToFront(index) {
        var from = target === null ? turn : target;
        var delta = ((index * step - from) % 360 + 540) % 360 - 180;
        target = from + delta;
        start();
    }

    stage.addEventListener('pointerenter', function () { hovering = true; });
    stage.addEventListener('pointerleave', function () { hovering = false; });
    stage.addEventListener('focusin', function (e) {
        focused = true;
        var book = e.target.closest('.shelf-book');
        if (book) bringToFront(books.indexOf(book));
    });
    stage.addEventListener('focusout', function (e) {
        if (!stage.contains(e.relatedTarget)) focused = false;
    });

    if (controls) {
        controls.addEventListener('click', function (e) {
            var button = e.target.closest('[data-shelf-turn]');
            if (!button) return;
            var from = target === null ? turn : target;
            target = Math.round(from / step) * step + Number(button.getAttribute('data-shelf-turn')) * step;
            start();
        });
    }

    if ('IntersectionObserver' in window) {
        new IntersectionObserver(function (entries) {
            onScreen = entries[0].isIntersecting;
            start();
        }).observe(stage);
    }
    document.addEventListener('visibilitychange', start);

    draw();
    start();
})();
